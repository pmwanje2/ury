import { ApprovalPinProvider } from '../src/components/ApprovalPinProvider';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import Settings from '../src/pages/Settings';
import Header from '../src/components/Header';
import { initI18n, t } from '../src/i18n';

// Theme T4 (fork #69 691ce2c5): managers pair a floor tablet and issue Staff PINs
// from the /pos header, gated by native POS Profile write permission.

const fixtures = vi.hoisted(() => ({
  callGet: vi.fn(),
  callPost: vi.fn(),
  root: {
    user: { name: 'manager@example.test', full_name: 'Manager', roles: ['URY Manager'] },
    orderSearchQuery: '',
    setOrderSearchQuery: vi.fn(),
  },
  pos: {
    searchQuery: '',
    setSearchQuery: vi.fn(),
    setShowVoluntaryClosing: vi.fn(),
    posProfile: { name: 'POS-1' } as Record<string, unknown> | null,
  },
}));

vi.mock('@ury/core', async (importOriginal) => ({
  ...await importOriginal<typeof import('@ury/core')>(),
  call: { get: fixtures.callGet, post: fixtures.callPost },
  logout: vi.fn(),
  withReturnContext: (path: string) => path,
  isPrintStatusDisabled: () => true,
  DESK_RETURN_STORAGE_KEY: 'ury:desk_return_to',
  parseFrappeError: (error: unknown, fallback: string) => {
    if (error && typeof error === 'object' && 'message' in error && typeof error.message === 'string') {
      return error.message;
    }
    return fallback;
  },
}));
vi.mock('../src/components/ReceiptCalibrationCard', () => ({ default: () => null }));
vi.mock('../src/components/POSCloseFlow', () => ({ default: () => null }));
vi.mock('../src/components/PrinterWatch', () => ({ PrinterStatusButton: () => null }));
vi.mock('../src/store/root-store', () => ({
  useRootStore: (selector?: (state: typeof fixtures.root) => unknown) =>
    selector ? selector(fixtures.root) : fixtures.root,
}));
vi.mock('../src/store/pos-store', () => ({
  usePOSStore: (selector?: (state: typeof fixtures.pos) => unknown) =>
    selector ? selector(fixtures.pos) : fixtures.pos,
}));

type DialogModule = { default: (props: Record<string, unknown>) => React.ReactElement | null };

async function dialog(name: 'PairTabletDialog' | 'StaffPinsDialog'): Promise<DialogModule['default']> {
  const path = `../src/components/${name}`;
  const mod = await import(/* @vite-ignore */ path).catch(() => null) as DialogModule | null;
  expect(mod?.default, `${name} must exist`).toBeTypeOf('function');
  return mod!.default;
}

let container: HTMLDivElement;
let root: Root;

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  await initI18n('en');
  fixtures.pos.posProfile = { name: 'POS-1', floor_pin_login: true };
  vi.stubGlobal('floor_pad', { paired: false, till_open: false, central_login: false });
  fixtures.callGet.mockImplementation(async (method: string) => {
    if (method === 'frappe.client.has_permission') return { message: { has_permission: true } };
    return { message: [] };
  });
  fixtures.callPost.mockResolvedValue({ message: {} });
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

async function render(element: React.ReactElement) {
  await act(async () => root.render(element));
}

async function settle() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

function button(label: string, scope: ParentNode = container): HTMLButtonElement {
  const match = [...scope.querySelectorAll<HTMLButtonElement>('button')]
    .find((candidate) => candidate.textContent?.trim() === label);
  expect(match, `button ${label} should exist`).toBeDefined();
  return match!;
}

function setInput(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

async function openManagerMenu() {
  await render(<MemoryRouter initialEntries={['/dashboard']}><ApprovalPinProvider><Header /></ApprovalPinProvider></MemoryRouter>);
  await settle();
  await act(async () => button('Manager').click());
  await settle();
}

describe('POS Header manager tablet setup access', () => {
  it('keeps Staff PINs and Pair this tablet hidden without POS Profile write permission', async () => {
    fixtures.callGet.mockImplementation(async (method: string) => {
      if (method === 'frappe.client.has_permission') return { message: { has_permission: false } };
      return { message: [] };
    });

    await openManagerMenu();

    expect(container.textContent).toContain('Logout');
    expect(container.textContent).not.toContain('Staff PINs');
    expect(container.textContent).not.toContain('Pair this tablet');
  });

  it('fails closed when the POS Profile permission lookup fails', async () => {
    fixtures.callGet.mockRejectedValue(new Error('permission lookup failed'));

    await openManagerMenu();

    expect(container.textContent).not.toContain('Staff PINs');
    expect(container.textContent).not.toContain('Pair this tablet');
  });

  it.each([false, true])('hides pairing and disables Staff PINs when floor PIN is off (central login %s)', async (central) => {
    fixtures.pos.posProfile!.floor_pin_login = false;
    vi.stubGlobal('floor_pad', { paired: false, has_paired_cookie: true, till_open: false, central_login: central });

    await openManagerMenu();
    expect(button(t('header.staff_pins')).disabled).toBe(true);
    expect(button(t('header.unpair_browser')).disabled).toBe(false);
    expect(container.textContent).not.toContain(t('header.pair_tablet'));
  });

  it('keeps pairing and Staff PINs available when floor PIN is on under central login (Phase 2)', async () => {
    fixtures.pos.posProfile!.floor_pin_login = true;
    vi.stubGlobal('floor_pad', { paired: false, has_paired_cookie: true, till_open: false, central_login: true });

    await openManagerMenu();
    expect(button(t('header.staff_pins')).disabled).toBe(false);
    expect(button(t('header.pair_tablet')).disabled).toBe(false);
    expect(button(t('header.unpair_browser')).disabled).toBe(false);
  });

  it('unpairs a paired manager browser and returns to /pos', async () => {
    const assign = vi.fn();
    vi.stubGlobal('window', new Proxy(window, {
      get(target, key) {
        if (key === 'confirm') return () => true;
        if (key === 'location') return { assign };
        if (key === 'floor_pad') return { paired: true, till_open: false };
        return Reflect.get(target, key, target);
      },
    }));
    await openManagerMenu();
    await act(async () => button('Unpair this device').click());
    expect(fixtures.callPost).toHaveBeenCalledWith('ury.ury_pos.floor_pin.unpair_device', { expected_user: fixtures.root.user.name });
    expect(assign).toHaveBeenCalledWith('/pos');
  });

  it('shows both manager actions after the native permission lookup succeeds', async () => {
    await openManagerMenu();

    expect(button('Staff PINs')).toBeDefined();
    expect(button('Pair this tablet').disabled).toBe(false);
    expect(fixtures.callGet).toHaveBeenCalledWith('frappe.client.has_permission', {
      doctype: 'POS Profile', docname: 'POS-1', perm_type: 'write',
    });
  });
});

describe('Settings floor devices', () => {
  async function openSettings() {
    await render(<MemoryRouter initialEntries={['/settings']}><ApprovalPinProvider><Settings /></ApprovalPinProvider></MemoryRouter>);
  }

  it.each([true, false])('reflects floor PIN enablement (%s) on both Staff PINs and pairing', async enabled => {
    fixtures.pos.posProfile!.floor_pin_login = enabled;
    await openSettings();
    expect(button(t('header.staff_pins')).disabled).toBe(!enabled);
    expect(button(t('header.pair_tablet')).disabled).toBe(!enabled);
    expect(container.textContent?.includes(t('pair_tablet.login_disabled'))).toBe(!enabled);
  });

  it.each([false, true])('keeps Unpair available after a policy change (central login %s)', async central => {
    fixtures.pos.posProfile!.floor_pin_login = false;
    vi.stubGlobal('floor_pad', { paired: false, has_paired_cookie: true, till_open: false, central_login: central });
    await openSettings();
    expect(button(t('header.unpair_browser')).disabled).toBe(false);
    expect(button(t('header.staff_pins')).disabled).toBe(true);
    expect(button(t('header.pair_tablet')).disabled).toBe(true);
  });

  it('keeps floor devices and Tablet sign-in available under central login (Phase 2)', async () => {
    fixtures.pos.posProfile!.floor_pin_login = true;
    vi.stubGlobal('floor_pad', { paired: false, till_open: false, central_login: true });
    await openSettings();
    expect(container.textContent).toContain(t('settings.floor_devices'));
    expect(button(t('header.staff_pins')).disabled).toBe(false);
    expect(button(t('header.pair_tablet')).disabled).toBe(false);
  });
});

describe('Staff PINs dialog', () => {
  it('requires confirmation to revoke a PIN across outlets', async () => {
    const StaffPinsDialog = await dialog('StaffPinsDialog');
    fixtures.callGet.mockResolvedValue({ message: [{ user: 'waiter', full_name: 'Waiter', has_pin: true }] });
    fixtures.callPost.mockResolvedValue({ message: { revoked: true, user: 'waiter' } });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    try {
      await render(<StaffPinsDialog posProfile="POS-1" open onOpenChange={vi.fn()} />);
      await act(async () => button('Revoke PIN').click());
      expect(fixtures.callPost).not.toHaveBeenCalled();
      await act(async () => button('Revoke PIN').click());
      expect(fixtures.callPost).toHaveBeenCalledExactlyOnceWith('ury.ury_pos.floor_pin.revoke_pin', { pos_profile: 'POS-1', user: 'waiter' });
      expect(container.textContent).toContain('Needs PIN');
    } finally {
      confirm.mockRestore();
    }
  });

  it('offers only revocation for ineligible staff with a lingering PIN', async () => {
    const StaffPinsDialog = await dialog('StaffPinsDialog');
    fixtures.callGet.mockResolvedValue({ message: [{ user: 'former', full_name: 'Former waiter', has_pin: true, can_issue: false }] });
    await render(<StaffPinsDialog posProfile="POS-1" open onOpenChange={vi.fn()} />);
    expect(button('Revoke PIN')).toBeDefined();
    expect(container.textContent).toContain('Revocation only');
    expect(container.textContent).not.toContain('New PIN');
  });

  it('loads staff with pin_staff and shows an issued PIN once without storing it', async () => {
    const StaffPinsDialog = await dialog('StaffPinsDialog');
    fixtures.callGet.mockResolvedValue({
      message: [{ user: 'waiter@example.test', full_name: 'Waiter One', has_pin: false }],
    });
    fixtures.callPost.mockResolvedValue({ message: { pin: '4821' } });

    await render(<StaffPinsDialog posProfile="POS-1" open={true} onOpenChange={vi.fn()} />);
    await settle();

    expect(fixtures.callGet).toHaveBeenCalledWith('ury.ury_pos.floor_pin.pin_staff', { pos_profile: 'POS-1' });
    expect(container.textContent).toContain('Waiter One');
    expect(container.textContent).toContain('Needs PIN');
    await act(async () => button('Give PIN').click());
    await settle();

    expect(fixtures.callPost).toHaveBeenCalledExactlyOnceWith(
      'ury.ury_pos.floor_pin.issue_pin', { pos_profile: 'POS-1', user: 'waiter@example.test' },
    );
    expect(container.textContent).toContain('4821');
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain('4821');

    await act(async () => button('Done').click());
    expect(container.textContent).not.toContain('4821');
  });

  it('maps URY_FLOOR_PIN_NOT_PERMITTED to stable localized copy', async () => {
    const StaffPinsDialog = await dialog('StaffPinsDialog');
    fixtures.callGet.mockRejectedValue({ message: 'URY_FLOOR_PIN_NOT_PERMITTED: refused' });

    await render(<StaffPinsDialog posProfile="POS-1" open={true} onOpenChange={vi.fn()} />);
    await settle();

    expect(container.textContent).toContain(t('errors.floor_pin_not_permitted'));
    expect(container.textContent).not.toContain('URY_FLOOR_PIN_NOT_PERMITTED');
  });

  it('maps URY_FLOOR_PIN_LOGIN_DISABLED on the staff list to its own copy', async () => {
    const StaffPinsDialog = await dialog('StaffPinsDialog');
    fixtures.callGet.mockRejectedValue({ message: 'URY_FLOOR_PIN_LOGIN_DISABLED: off' });

    await render(<StaffPinsDialog posProfile="POS-1" open={true} onOpenChange={vi.fn()} />);
    await settle();

    expect(t('staff_pins.login_disabled')).not.toBe('staff_pins.login_disabled');
    expect(container.textContent).toContain(t('staff_pins.login_disabled'));
    expect(container.textContent).not.toContain(t('errors.floor_pin_not_permitted'));
    expect(container.textContent).not.toContain('URY_FLOOR_PIN_LOGIN_DISABLED');
  });

  it('maps URY_FLOOR_PIN_TARGET_INELIGIBLE on Give PIN to its own copy', async () => {
    const StaffPinsDialog = await dialog('StaffPinsDialog');
    fixtures.callGet.mockResolvedValue({
      message: [{ user: 'waiter@example.test', full_name: 'Waiter One', has_pin: false }],
    });
    fixtures.callPost.mockRejectedValue({ message: 'URY_FLOOR_PIN_TARGET_INELIGIBLE: no' });

    await render(<StaffPinsDialog posProfile="POS-1" open={true} onOpenChange={vi.fn()} />);
    await settle();
    await act(async () => button('Give PIN').click());
    await settle();

    expect(t('staff_pins.target_ineligible')).not.toBe('staff_pins.target_ineligible');
    expect(container.textContent).toContain(t('staff_pins.target_ineligible'));
    expect(container.textContent).not.toContain(t('errors.floor_pin_not_permitted'));
    expect(container.textContent).not.toContain('URY_FLOOR_PIN_TARGET_INELIGIBLE');
  });
});

describe('Pair this tablet dialog', () => {
  it('blocks a direct form submission when pairing becomes unavailable', async () => {
    const PairTabletDialog = await dialog('PairTabletDialog');
    await render(<PairTabletDialog pairingAvailable open onOpenChange={vi.fn()} posProfile="POS-1" />);
    setInput(container.querySelector<HTMLInputElement>('input[name="tablet_label"]')!, 'Tablet');
    await render(<PairTabletDialog pairingAvailable={false} open onOpenChange={vi.fn()} posProfile="POS-1" />);
    await act(async () => container.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
    expect(fixtures.callPost).not.toHaveBeenCalled();
    expect(button('Pair tablet').disabled).toBe(true);
  });

  it('requires a non-blank label and refuses labels over 80 characters before posting', async () => {
    const PairTabletDialog = await dialog('PairTabletDialog');
    await render(<PairTabletDialog pairingAvailable open={true} onOpenChange={vi.fn()} posProfile="POS-1" />);
    expect(container.textContent).toContain('disables Sign in with Maximus');
    const input = container.querySelector<HTMLInputElement>('input[name="tablet_label"]')!;
    const form = container.querySelector('form')!;

    setInput(input, '   ');
    await act(async () => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
    expect(fixtures.callPost).not.toHaveBeenCalled();
    expect(container.textContent).toContain(t('pair_tablet.label_required'));

    setInput(input, 'x'.repeat(81));
    await act(async () => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
    expect(fixtures.callPost).not.toHaveBeenCalled();
    expect(container.textContent).toContain(t('pair_tablet.label_too_long'));
    expect(input.maxLength).toBe(80);
  });

  it('posts the selected profile and label, then reloads after pairing succeeds', async () => {
    const PairTabletDialog = await dialog('PairTabletDialog');
    const reload = vi.fn();
    const browserWindow = window;
    vi.stubGlobal('window', new Proxy(browserWindow, {
      get(target, key) {
        if (key === 'location') return { reload };
        return Reflect.get(target, key, target);
      },
    }));
    await render(<PairTabletDialog pairingAvailable open={true} onOpenChange={vi.fn()} posProfile="POS-1" />);
    setInput(container.querySelector<HTMLInputElement>('input[name="tablet_label"]')!, 'Floor tablet 1');

    await act(async () => button('Pair tablet').click());
    await settle();

    expect(fixtures.callPost).toHaveBeenCalledExactlyOnceWith(
      'ury.ury_pos.floor_pin.pair_device', { pos_profile: 'POS-1', label: 'Floor tablet 1' },
    );
    expect(reload).toHaveBeenCalledExactlyOnceWith();
  });

  it.each([
    ['URY_FLOOR_PIN_NOT_PERMITTED', 'errors.floor_pin_not_permitted'],
    ['URY_FLOOR_TABLET_LABEL_INVALID', 'pair_tablet.label_invalid'],
    ['URY_FLOOR_PIN_LOGIN_DISABLED', 'pair_tablet.login_disabled'],
  ])('maps %s to stable localized copy', async (code, key) => {
    const PairTabletDialog = await dialog('PairTabletDialog');
    fixtures.callPost.mockRejectedValue({ message: `${code}: refused` });
    await render(<PairTabletDialog pairingAvailable open={true} onOpenChange={vi.fn()} posProfile="POS-1" />);
    setInput(container.querySelector<HTMLInputElement>('input[name="tablet_label"]')!, 'Floor tablet 1');

    await act(async () => button('Pair tablet').click());
    await settle();

    expect(t(key)).not.toBe(key);
    expect(container.textContent).toContain(t(key));
    expect(container.textContent).not.toContain(code);
  });
});

describe('manager tablet setup translations', () => {
  it.each([
    ['en', 'POS manager'],
    ['ar', 'مدير نقطة البيع'],
    ['fr', 'responsable du point de vente'],
    ['es', 'responsable del punto de venta'],
  ])('explains manager recovery in %s', async (language, manager) => {
    await initI18n(language);
    const guidance = t('floor_pin.paired_guidance');
    expect(guidance).toContain(manager);
    expect(guidance).toContain('/pos');
  });

  it.each([
    ['en', 'Staff PINs'],
    ['ar', 'أرقام PIN للموظفين'],
    ['fr', 'PIN du personnel'],
    ['es', 'PIN del personal'],
  ])('includes the manager setup strings in %s', async (language, expected) => {
    await initI18n(language);
    expect(t('header.staff_pins')).toContain(expected);
    for (const key of ['header.pair_tablet', 'pair_tablet.label', 'pair_tablet.login_disabled', 'staff_pins.give_pin', 'staff_pins.login_disabled', 'staff_pins.target_ineligible', 'floor_pin.title', 'floor_pin.refused', 'floor_pin.try_again']) {
      expect(t(key), `${language} ${key}`).not.toBe(key);
    }
  });
});

it('offers Switch waiter for a PIN-authenticated manager with a stay role', async () => {
  const { setFloorSessionMarker } = await import('../src/lib/floor-session');
  setFloorSessionMarker(fixtures.root.user.name, false, '', 'pin');
  window.floor_pad = { paired: true, till_open: true };
  fixtures.pos.posProfile!.custom_floor_stay_signed_in_roles = [{ role: 'URY Manager' }];
  try {
    await openManagerMenu();
    expect(button(t('header.switch_waiter'))).toBeDefined();
  } finally { delete window.floor_pad; }
});

it('explains central login and bridges from a blocked pair dialog to Staff PINs before labeling', async () => {
  vi.stubGlobal('floor_pad', { central_login: true });
  fixtures.pos.posProfile!.floor_pairing_readiness = {
    ready: false, policy_enabled: true, profile_pairable: true, floor_roles_configured: true,
    manager_role_eligible: true, manager_pin_count: 0, staff_pin_count: 4, caller_is_manager: true,
    caller_can_enroll_self: true, caller_has_floor_pin: false, blocking_reasons: ['NO_MANAGER_PIN'],
  };
  await openManagerMenu();
  await act(async () => button('Pair this tablet').click());
  expect(container.textContent).not.toContain('disables Sign in with Maximus');
  expect(container.textContent).toContain('Sign in with Maximus');
  expect(button('Pair tablet').disabled).toBe(true);
  expect(container.textContent).toMatch(/manager Floor PIN/i);
  await act(async () => button('Enroll my Floor PIN first').click());
  expect(fixtures.callGet).toHaveBeenCalledWith('ury.ury_pos.floor_pin.pin_staff', { pos_profile: 'POS-1' });
});

it('reports a PIN change after revocation', async () => {
  const StaffPinsDialog = await dialog('StaffPinsDialog');
  fixtures.callGet.mockResolvedValue({ message: [{ user: 'waiter', full_name: 'Waiter', has_pin: true }] });
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
  const changed = vi.fn();
  try {
    await render(<StaffPinsDialog posProfile="POS-1" open onOpenChange={vi.fn()} onPinsChanged={changed} />);
    await act(async () => button('Revoke PIN').click());
    expect(changed).toHaveBeenCalledOnce();
  } finally {
    confirm.mockRestore();
  }
});
