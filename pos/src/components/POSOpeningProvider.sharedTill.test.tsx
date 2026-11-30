// Ported from fork pos/tests/POSOpeningProvider.test.tsx (#6: 82a14437, 40473b54;
// #71: 0dfeecc1, a2f057c9). The v16 provider gates only transactional routes,
// so these tests run on /orders and use the real POSOpeningScreen.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { initI18n } from '../i18n';
import {
  checkPOSOpening, createPOSOpening, getPOSOpeningContext, validatePOSClose, type POSOpeningContext,
} from '../lib/pos-opening-api';
import { getChecklist } from '../lib/checklist-api';
import { REVOCATIONS, openingRevocationSnapshot, reconcileOnlineOpening, isOpeningRevoked, readConfirmedOpening, revokeConfirmedOpening, writeConfirmedOpening } from '../lib/confirmed-opening';
import POSOpeningProvider from './POSOpeningProvider';

const state = vi.hoisted(() => ({
  switchOutlet: vi.fn(),
  fetchPosProfile: vi.fn(),
  closing: false,
  profile: { name: 'POS-1', company: 'Test Co', custom_daily_pos_close: 1, ury_offline_capture: 1 as number | string | boolean },
  user: { name: 'operator@example.com', roles: ['URY Cashier'] },
}));
vi.mock('../store/root-store', () => ({ useRootStore: () => ({ user: state.user }) }));
vi.mock('../store/pos-store', () => ({ usePOSStore: Object.assign(() => ({
  posProfile: state.profile, switchOutlet: state.switchOutlet, fetchPosProfile: state.fetchPosProfile, showVoluntaryClosing: state.closing, setShowVoluntaryClosing: vi.fn(),
}), { getState: () => ({ posProfile: state.profile }) }) }));
vi.mock('../lib/pos-opening-api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../lib/pos-opening-api')>(),
  checkPOSOpening: vi.fn(), getPOSOpeningContext: vi.fn(),
  createPOSOpening: vi.fn(), validatePOSClose: vi.fn(),
}));
vi.mock('@ury/ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('@ury/ui')>(),
  Select: ({ children, value, onValueChange }: { children: React.ReactNode, value: string, onValueChange: (value: string) => void }) =>
    <select value={value} onChange={event => onValueChange(event.target.value)}>{children}</select>,
  SelectItem: ({ children, value }: { children: React.ReactNode, value: string }) => <option value={value}>{children}</option>,
}));
vi.mock('../lib/checklist-api', () => ({ getChecklist: vi.fn() }));
let completeChecklist: () => void;
vi.mock('./ChecklistGateDialog', () => ({
  default: ({ onComplete }: { onComplete: () => void }) => {
    completeChecklist = onComplete;
    return <button type="button" onClick={onComplete}>Finish opening checklist</button>;
  },
}));
vi.mock('./POSClosingDialog', () => ({ default: ({ onClosingSubmitted }: { onClosingSubmitted: () => void }) => (
  <><input aria-label="Cash count" /><button onClick={onClosingSubmitted}>Submit closing</button></>
) }));

let container: HTMLDivElement;
let root: Root;
const opening = {
  name: 'OPEN-1', company: 'Test Co', pos_profile: 'POS-1',
  period_start_date: '2026-10-11 08:00:00',
};
const context = {
  company: 'Test Co', allowed_profiles: [{ name: 'POS-1' }], selected_profile: 'POS-1',
  payment_modes: [{ mode_of_payment: 'Cash', opening_amount: 0 }],
  user: 'operator@example.com', user_full_name: 'Current Operator',
  branch: 'Branch A', restaurant: 'Rest A', daily_close_pending: false,
  multi_cashier: { enabled: false, main_cashier_open: false, main_cashier_configured: false },
  permissions: { create: true, submit: true },
  occupied_entry: { name: 'OPEN-1', user_full_name: 'Till Opener',
    period_start_date: '2026-10-11 08:00:00', joinable: true },
};
const asContext = (value: unknown) => value as POSOpeningContext;

beforeEach(async () => {
  Object.defineProperty(navigator, 'locks', { configurable: true, value: {
    request: (_name: string, run: () => unknown) => Promise.resolve(run()),
  } });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.clearAllMocks();
  state.fetchPosProfile.mockReset();
  state.closing = false;
  state.user = { ...state.user, name: context.user };
  sessionStorage.clear();
  localStorage.clear();
  state.profile.ury_offline_capture = 1;
  state.profile.custom_daily_pos_close = 1;
  await initI18n('en');
  vi.mocked(checkPOSOpening).mockResolvedValue({ message: [] });
  vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext(context));
  vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Success', business_day_end_ms: Date.now() + 86400000 });
  vi.mocked(getChecklist).mockResolvedValue({ items: [], logName: null, logStatus: 'Complete', blockedBy: null });
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

function Billing() {
  const navigate = useNavigate();
  return (
    <main>
      POS workspace
      <button type="button" onClick={() => navigate('/orders')}>Open billing</button>
      <button onClick={() => navigate('/dashboard')}>Dashboard</button>
    </main>
  );
}

async function render(path = '/orders') {
  await act(async () => root.render(
    <MemoryRouter initialEntries={[path]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <POSOpeningProvider><Billing /></POSOpeningProvider>
    </MemoryRouter>,
  ));
}

function continueButton() {
  const button = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Continue');
  expect(button, 'Eligible operator must have a Continue button').toBeDefined();
  return button!;
}

describe('shared till continuation', () => {
  it('resumes the existing opening through the checklist and daily-close path without creating one', async () => {
    await render();
    expect(container.textContent).toContain('Till opened by Till Opener since');
    expect(container.querySelector('input')).toBeNull();
    expect(container.textContent).not.toContain('POS workspace');
    vi.mocked(getChecklist).mockClear();
    await act(async () => continueButton().click());
    expect(container.textContent).toContain('POS workspace');
    expect(getChecklist).toHaveBeenCalledWith('POS-1', 'Opening');
    expect(validatePOSClose).toHaveBeenCalledWith('POS-1');
    expect(createPOSOpening).not.toHaveBeenCalled();
    expect(checkPOSOpening).toHaveBeenCalledWith('operator@example.com');
  });

  it('does not offer Continue or an opening form on a non-joinable occupied till', async () => {
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context,
      occupied_entry: { ...context.occupied_entry, joinable: false },
    }));
    await render();
    expect(container.textContent).toContain('must close the shift');
    expect(container.querySelector('input')).toBeNull();
    expect(container.textContent).not.toMatch(/Continue|POS workspace/);
    expect(createPOSOpening).not.toHaveBeenCalled();
  });

  it('can continue without permission to create or submit a new opening', async () => {
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, permissions: { create: false, submit: false } }));
    await render();
    await act(async () => continueButton().click());
    expect(container.textContent).toContain('POS workspace');
    expect(createPOSOpening).not.toHaveBeenCalled();
  });

  it('prioritizes selected-profile daily close over a shift elsewhere on Continue', async () => {
    await render();
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({
      ...context, daily_close_pending: true, daily_close_opening_entry: opening.name, occupied_entry: { ...context.occupied_entry, joinable: false },
    }));
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [{ ...opening, name: 'OPEN-2', pos_profile: 'POS-2' }] });
    await act(async () => continueButton().click());
    expect(container.textContent).toContain("Yesterday's session was never closed");
    expect(container.textContent).not.toMatch(/Open Session Elsewhere|Continue to POS|POS workspace/i);
  });

  it('keeps the daily-close gate on continuation', async () => {
    await render();
    vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Failed' });
    await act(async () => continueButton().click());
    expect(container.textContent).not.toContain('POS workspace');
    expect(container.textContent).toContain("Yesterday's session was never closed");
  });

  it('rechecks for a newly pending daily close on Continue', async () => {
    await render();
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, daily_close_pending: true }));
    await act(async () => continueButton().click());
    expect(container.textContent).not.toContain('POS workspace');
    expect(container.textContent).toContain("Yesterday's session was never closed");
    expect(createPOSOpening).not.toHaveBeenCalled();
  });

  it('keeps a fast register gated without offering to close the cashier’s till', async () => {
    const cutoff = Date.parse('2026-10-12T05:00:00Z');
    const clock = vi.spyOn(Date, 'now').mockReturnValue(cutoff + 60_000);
    try {
      vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
      vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Success', business_day_end_ms: cutoff });
      await render('/register');
      expect(container.textContent).not.toContain('Close Previous Session');
      expect(container.textContent).toContain('Retry');
      expect(container.textContent).toContain('Contact your manager');
      expect(container.textContent).not.toContain('POS workspace');
      expect(container.querySelector('[aria-label="Cash count"]')).toBeNull();
    } finally {
      clock.mockRestore();
    }
  });

  it.each(['Failed', 'Success'])('offers Close Previous Session on a fresh desktop with stale daily-close settings (validation %s)', async message => {
    state.profile.custom_daily_pos_close = 0;
    vi.mocked(validatePOSClose).mockResolvedValue({ message, overdue_opening: opening.name });
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({
      ...context, daily_close_pending: true, daily_close_opening_entry: opening.name, occupied_entry: { ...context.occupied_entry, joinable: false },
    }));
    await render('/register');
    expect(getChecklist).toHaveBeenCalledWith('POS-1', 'Opening');
    const close = [...container.querySelectorAll('button')].find(button => button.textContent === 'Close Previous Session');
    expect(close).toBeDefined();
    expect(container.textContent).not.toContain('Till already open');
    await act(async () => close!.click());
    expect(container.textContent).toContain('Submit closing');
  });

  async function notifyClose(id: string) {
    await act(async () => {
      window.dispatchEvent(new StorageEvent('storage', {
        key: REVOCATIONS, newValue: JSON.stringify({ entries: [{ id }] }),
      }));
    });
  }

  it.each([opening.name, undefined])('rechecks a paired multi-cashier close with overdue ID %s', async id => {
    vi.stubGlobal('floor_pad', { paired: true, till_open: true });
    const live = { ...context, occupied_entry: null,
      multi_cashier: { enabled: true, main_cashier_open: true, main_cashier_configured: true } };
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext(live)).mockResolvedValueOnce(asContext({
      ...live, daily_close_pending: true, daily_close_opening_entry: id,
    }));
    await render('/register');
    expect(container.textContent).toContain(id ? 'Close Previous Session' : 'Contact your manager');
    if (id) {
      await notifyClose('OTHER-TILL');
      expect(checkPOSOpening).toHaveBeenCalledTimes(1);
    }
    await notifyClose(opening.name);
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('Close Previous Session');
    expect(container.querySelector('input')).not.toBeNull();
  });

  it.each(['during validation', 'after dialog'])('rechecks an unknown overdue sibling %s', async timing => {
    vi.stubGlobal('floor_pad', { paired: true, till_open: true });
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({
      ...context, multi_cashier: { ...context.multi_cashier, enabled: true },
    }));
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    let finish!: (response: { message: string }) => void;
    vi.mocked(validatePOSClose).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await render();
    if (timing === 'during validation') await notifyClose('OVERDUE-B');
    await act(async () => finish({ message: 'Failed' }));
    if (timing === 'after dialog') {
      expect(container.textContent).toContain('Contact your manager');
      expect(container.textContent).toMatch(/retry/i);
      expect(container.textContent).not.toContain('Close Previous Session');
      expect(container.querySelector('[aria-label="Cash count"]')).toBeNull();
      await notifyClose('OVERDUE-B');
    }
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain('POS workspace');
  });

  it('preserves a close form for the explicitly identified sibling', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    vi.mocked(validatePOSClose).mockResolvedValueOnce({ message: 'Failed', overdue_opening: 'OVERDUE-B' });
    await render();
    const close = [...container.querySelectorAll('button')].find(button => button.textContent === 'Close Previous Session');
    await act(async () => close!.click());
    const count = container.querySelector<HTMLInputElement>('[aria-label="Cash count"]')!;
    count.value = '75';
    await notifyClose(opening.name);
    expect(container.querySelector('[aria-label="Cash count"]')).toBe(count);
    expect(count.value).toBe('75');
  });

  it('discards a desktop opening context delayed past a cross-tab close', async () => {
    let release!: (response: POSOpeningContext) => void;
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }))
      .mockReturnValueOnce(new Promise(resolve => { release = resolve; }));
    await render('/register');
    expect(getPOSOpeningContext).toHaveBeenCalledTimes(1);
    await notifyClose(opening.name);
    await act(async () => release(asContext({ ...context, daily_close_pending: true })));
    expect(getPOSOpeningContext).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('Close Previous Session');
    expect(container.querySelector('input')).not.toBeNull();
  });

  it('preserves overdue cash counts when another till closes', async () => {
    vi.mocked(getPOSOpeningContext).mockResolvedValueOnce(asContext({
      ...context, daily_close_pending: true, daily_close_opening_entry: opening.name,
    }));
    await render('/register');
    const close = [...container.querySelectorAll('button')].find(button => button.textContent === 'Close Previous Session');
    await act(async () => close!.click());
    const count = container.querySelector<HTMLInputElement>('[aria-label="Cash count"]')!;
    count.value = '125';
    await notifyClose('OTHER-TILL');
    expect(container.querySelector('[aria-label="Cash count"]')).toBe(count);
    expect(count.value).toBe('125');
    expect(checkPOSOpening).toHaveBeenCalledTimes(1);
    await notifyClose(opening.name);
    expect(container.querySelector('[aria-label="Cash count"]')).toBeNull();
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
  });

  it('rechecks a stale overdue validation after a pending close notification', async () => {
    let release!: (response: { message: string; overdue_opening: string }) => void;
    vi.mocked(validatePOSClose).mockReturnValueOnce(new Promise(resolve => { release = resolve; }));
    await render('/register');
    expect(validatePOSClose).toHaveBeenCalledTimes(1);
    await notifyClose(opening.name);
    await act(async () => release({ message: 'Failed', overdue_opening: opening.name }));
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
    expect(validatePOSClose).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('Close Previous Session');
  });

  it('rechecks admission when another tab closes the overdue personal opening', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValueOnce({ message: [opening] });
    vi.mocked(validatePOSClose).mockResolvedValueOnce({ message: 'Failed' });
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }));
    await render('/register');
    expect(container.textContent).toContain('Contact your manager');
    await act(async () => {
      window.dispatchEvent(new StorageEvent('storage', {
        key: REVOCATIONS, newValue: JSON.stringify({ entries: [{ id: opening.name }] }),
      }));
    });
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('Close Previous Session');
    expect(container.querySelector('input')).not.toBeNull();
  });

  it('keeps the opening checklist gate and resumes the same till when completed', async () => {
    await render();
    vi.mocked(getChecklist).mockResolvedValue({ items: [], logName: 'LOG-1', logStatus: 'Pending', blockedBy: null });
    await act(async () => continueButton().click());
    expect(container.textContent).not.toContain('POS workspace');
    const finish = [...container.querySelectorAll('button')].find((b) => b.textContent === 'Finish opening checklist');
    expect(finish).toBeDefined();
    vi.mocked(getChecklist).mockResolvedValue({ items: [], logName: 'LOG-1', logStatus: 'Complete', blockedBy: null });
    await act(async () => finish!.click());
    expect(container.textContent).toContain('POS workspace');
    expect(createPOSOpening).not.toHaveBeenCalled();
  });

  it('does not let a shared entry bypass the existing company/profile guard', async () => {
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, company: 'Other Co' }));
    await render();
    vi.mocked(getChecklist).mockClear();
    await act(async () => continueButton().click());
    expect(container.textContent).not.toContain('POS workspace');
    expect(getChecklist).not.toHaveBeenCalled();
  });

  it('keeps own-opening resume working without a Continue screen', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    expect(getPOSOpeningContext).not.toHaveBeenCalled();
    expect(getChecklist).toHaveBeenCalledWith('POS-1', 'Opening');
  });
});

describe('floor order routes (#71, upstream route gating)', () => {
  it('admits a waiter on the floor order route without the opening screen', async () => {
    state.user = { name: 'waiter@example.com', roles: ['URY Captain'] };
    try {
      await render('/order');
      expect(container.textContent).toContain('POS workspace');
      expect(container.textContent).not.toContain('Till already open');
    } finally {
      state.user = { name: 'operator@example.com', roles: ['URY Cashier'] };
    }
  });

  it('shows the opening gate again after a router push from /order to a billing route', async () => {
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }));
    await render('/order');
    expect(container.textContent).toContain('POS workspace');
    const openBilling = [...container.querySelectorAll('button')].find((b) => b.textContent === 'Open billing');
    await act(async () => openBilling!.click());
    expect(container.textContent).toContain('Open POS Session');
    expect(container.textContent).not.toContain('POS workspace');
  });
});

describe('paired shared till', () => {
  const cacheKey = 'ury_offline_opening:' + state.user.name;
  beforeEach(() => {
    vi.stubGlobal('floor_pad', { paired: true, till_open: true });
    sessionStorage.removeItem(cacheKey);
  });
  afterEach(() => sessionStorage.removeItem(cacheKey));

  it.each([
    { label: 'empty array', message: [] },
    { label: 'legacy 1', message: 1 },
  ])('admits the operator and caches the verified opening for $label', async ({ message }) => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message });
    await render('/pos/orders');
    expect(container.textContent).toContain('POS workspace');
    expect(container.textContent).not.toContain('Till opened by');
    expect(getPOSOpeningContext).toHaveBeenCalledWith(state.profile.name);
    expect(JSON.parse(sessionStorage.getItem(cacheKey)!)).toMatchObject(opening);
    expect(createPOSOpening).not.toHaveBeenCalled();
  });

  it('ignores a paired shift lookup that finishes after the operator changes', async () => {
    let finishLookup!: (value: POSOpeningContext) => void;
    const pending = new Promise<POSOpeningContext>(resolve => { finishLookup = resolve; });
    vi.mocked(getPOSOpeningContext)
      .mockResolvedValue(asContext({ ...context, occupied_entry: null }))
      .mockReturnValueOnce(pending);
    await render();
    expect(getPOSOpeningContext).toHaveBeenCalledTimes(1);

    const firstUser = state.user;
    try {
      state.user = { ...firstUser, name: 'second@example.com' };
      await render();
      expect(container.textContent).toContain('Open POS Session');
      await act(async () => finishLookup(asContext(context)));
      expect.soft(container.textContent).toContain('Open POS Session');
      expect.soft(container.textContent).not.toContain('POS workspace');
      expect(sessionStorage.getItem(cacheKey)).toBeNull();
    } finally {
      state.user = firstUser;
    }
  });

  it('uses the confirmed opening when the paired shift lookup loses connectivity', async () => {
    await writeConfirmedOpening(cacheKey, { ...opening, daily_pos_close: true, business_day_end_ms: Date.now() + 86400000 }, () => true);
    const confirmed = sessionStorage.getItem(cacheKey);
    vi.mocked(getPOSOpeningContext).mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await render();
    expect.soft(sessionStorage.getItem(cacheKey)).toBe(confirmed);
    expect.soft(getChecklist).not.toHaveBeenCalled();
    expect(container.textContent).toContain('POS workspace');
  });

  it('defers paired shift lookup until navigation from the dashboard to orders', async () => {
    await render('/dashboard');
    expect(container.textContent).toContain('POS workspace');
    expect(getPOSOpeningContext).not.toHaveBeenCalled();
    await act(async () => container.querySelector('button')!.click());
    expect(getPOSOpeningContext).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain('POS workspace');
    expect(JSON.parse(sessionStorage.getItem(cacheKey)!)).toMatchObject(opening);
  });

  it('keeps the checklist ahead of daily close and cache confirmation', async () => {
    vi.mocked(getChecklist).mockResolvedValueOnce({ items: [], logName: 'LOG-1', logStatus: 'Pending', blockedBy: null });
    await render();
    expect(container.textContent).toContain('Finish opening checklist');
    expect(validatePOSClose).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(cacheKey)).toBeNull();
    await act(async () => container.querySelector('button')!.click());
    expect(container.textContent).toContain('POS workspace');
    expect(checkPOSOpening).toHaveBeenCalledTimes(1);
  });

  it('expires a paired admission at the live cutoff when the cached policy is disabled', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-11-20T04:58:00Z'));
      state.profile.custom_daily_pos_close = 0;
      const deadline = Date.parse('2026-11-20T05:00:00Z');
      vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Success', business_day_end_ms: deadline });
      await render('/register');
      expect(container.textContent).toContain('POS workspace');
      expect.soft(readConfirmedOpening(cacheKey)).toMatchObject({ daily_pos_close: true, business_day_end_ms: deadline });
      vi.mocked(checkPOSOpening).mockRejectedValue(new TypeError('Failed to fetch'));
      await act(async () => vi.advanceTimersByTimeAsync(180000));
      expect(container.textContent).not.toContain('POS workspace');
      expect(container.textContent).toContain('Retry');
      expect(readConfirmedOpening(cacheKey)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('honors live daily-close pending on auto-join with a stale profile', async () => {
    state.profile.custom_daily_pos_close = 0;
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, daily_close_pending: true }));
    await render('/register');
    expect(container.textContent).toContain("Yesterday's session was never closed");
    expect(container.textContent).not.toContain('POS workspace');
    expect(sessionStorage.getItem(cacheKey)).toBeNull();
  });

  it('blocks billing and cache confirmation when daily close is pending', async () => {
    vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Failed' });
    await render();
    expect(container.textContent).toContain("Yesterday's session was never closed");
    expect(container.textContent).not.toContain('POS workspace');
    expect(sessionStorage.getItem(cacheKey)).toBeNull();
  });

  it.each([
    ['no shift', { occupied_entry: null }],
    ['not joinable', { occupied_entry: { ...context.occupied_entry, joinable: false } }],
    ['missing joinability', { occupied_entry: { ...context.occupied_entry, joinable: undefined } }],
    ['missing entry name', { occupied_entry: { ...context.occupied_entry, name: undefined } }],
    ['separate shifts', { multi_cashier: { ...context.multi_cashier, enabled: true } }],
    ['other profile', { selected_profile: 'POS-2' }],
    ['other company', { company: 'Other Co' }],
  ] as const)('returns to the opening screen for %s', async (_, changes) => {
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, ...changes }));
    await render();
    expect(container.textContent).toMatch(/Till already open|Open POS Session/i);
    expect(container.textContent).not.toContain('POS workspace');
    expect(sessionStorage.getItem(cacheKey)).toBeNull();
  });

  it('lets the opening screen load normally after a failed auto-join lookup', async () => {
    vi.mocked(getPOSOpeningContext).mockRejectedValueOnce(new Error('Unavailable'));
    await render();
    continueButton();
    expect(container.textContent).not.toContain('POS workspace');
  });

  it('requires Continue if the paired floor pad is inactive', async () => {
    vi.stubGlobal('floor_pad', { paired: true, till_open: false });
    await render();
    continueButton();
    expect(container.textContent).not.toContain('POS workspace');
  });
});


describe('opening session lifecycle', () => {
  const cacheKey = 'ury_offline_opening:' + context.user;

  it('keeps a desktop operator in billing when Continue refreshes the same profile', async () => {
    state.fetchPosProfile.mockImplementation(() => { state.profile = { ...state.profile }; });
    await render();
    await act(async () => continueButton().click());
    expect(state.fetchPosProfile).toHaveBeenCalledOnce();
    expect(container.textContent).toContain('POS workspace');
    expect(checkPOSOpening).toHaveBeenCalledTimes(1);
  });

  it.each(['Success', 'Failed'])('revalidates a joined till when daily close is enabled (%s)', async result => {
    vi.stubGlobal('floor_pad', { paired: true, till_open: true });
    state.profile = { ...state.profile, custom_daily_pos_close: 0 };
    await render();
    expect(container.textContent).toContain('POS workspace');
    expect(validatePOSClose).toHaveBeenCalledWith('POS-1');
    vi.mocked(validatePOSClose).mockClear();

    state.profile = { ...state.profile, custom_daily_pos_close: 1 };
    vi.mocked(validatePOSClose).mockResolvedValue({ message: result });
    await render();
    if (result === 'Failed') {
      expect(container.textContent).toContain("Yesterday's session was never closed");
      expect(container.textContent).not.toContain('POS workspace');
    } else {
      expect(container.textContent).toContain('POS workspace');
    }
    expect(validatePOSClose).toHaveBeenCalledWith('POS-1');
  });

  it('ignores the previous operator’s late checklist completion', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValueOnce({ message: [opening] });
    vi.mocked(getChecklist).mockResolvedValueOnce({ items: [], logName: 'LOG', logStatus: 'Pending', blockedBy: null });
    await render();
    expect(container.textContent).toContain('Finish opening checklist');
    const finish = completeChecklist;
    state.user = { ...state.user, name: 'second@example.com' };
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }));
    await render();
    expect(container.textContent).toContain('Open POS Session');
    await act(async () => finish());
    expect.soft(container.textContent).toContain('Open POS Session');
    expect(sessionStorage.getItem(cacheKey)).toBeNull();
  });

  it('ignores a late opening screen 403 after the next operator enters billing', async () => {
    let reject!: (error: unknown) => void;
    vi.mocked(getPOSOpeningContext).mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }));
    await render();
    expect(getPOSOpeningContext).toHaveBeenCalledOnce();
    state.user = { ...state.user, name: 'second@example.com' };
    vi.mocked(checkPOSOpening).mockResolvedValueOnce({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    await act(async () => reject({ httpStatus: 403 }));
    expect(container.textContent).toContain('POS workspace');
  });
});

describe('offline admission after a policy change or close', () => {
  const key = 'ury_offline_opening:' + context.user;
  it.each([0, 1])('requires confirmation under daily close when previously confirmed with policy %i', async policy => {
    state.profile.custom_daily_pos_close = policy;
    if (!policy) vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Success' });
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    await act(async () => container.querySelectorAll('button')[1].click());
    state.profile.custom_daily_pos_close = 1;
    vi.mocked(validatePOSClose).mockRejectedValue(new TypeError('Failed to fetch'));
    await act(async () => container.querySelector('button')!.click());
    expect(validatePOSClose).toHaveBeenCalledWith(state.profile.name);
    expect(container.textContent.includes('POS workspace')).toBe(policy === 1);
  });

  it('revokes a sibling tab immediately and rejects stale session data on offline remount', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    const cached = sessionStorage.getItem(key)!;
    // The closing tab has its own window and session, but shares localStorage.
    const dispatch = vi.spyOn(window, 'dispatchEvent').mockReturnValue(true);
    try {
      await revokeConfirmedOpening('other-cashier', opening.name);
    } finally {
      dispatch.mockRestore();
    }
    for (let i = 0; i < localStorage.length; i++) {
      const signal = localStorage.key(i)!;
      await act(async () => {
        window.dispatchEvent(new StorageEvent('storage', { key: signal, newValue: localStorage.getItem(signal) }));
      });
    }
    expect.soft(container.textContent).not.toContain('POS workspace');
    expect.soft(sessionStorage.getItem(key)).toBeNull();
    await act(async () => root.unmount());
    root = createRoot(container);
    sessionStorage.setItem(key, cached);
    vi.mocked(checkPOSOpening).mockRejectedValue(new TypeError('Failed to fetch'));
    await render('/orders');
    expect(container.textContent).not.toContain('POS workspace');
  });
});

describe('bounded cross-tab revocation', () => {
  const key = 'ury_offline_opening:' + context.user;

  async function offlineRemount() {
    await act(async () => root.unmount());
    root = createRoot(container);
    vi.mocked(checkPOSOpening).mockRejectedValue(new TypeError('Failed to fetch'));
    await render();
  }

  it.each([false, true])('invalidates only pre-reopen offline copies under quota pressure %s', async limited => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    const before = sessionStorage.getItem(key)!;
    await act(async () => root.unmount());
    root = createRoot(container);
    const original = Storage.prototype.setItem;
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k, value) {
      if (limited && this === localStorage && value.length > 60) throw new DOMException('Full', 'QuotaExceededError');
      original.call(this, k, value);
    });
    try {
      await revokeConfirmedOpening('closer', opening.name);
      const closedSize = localStorage.getItem(REVOCATIONS)!.length;
      await render();
      expect(container.textContent).toContain('POS workspace');
      if (limited) expect(localStorage.getItem(REVOCATIONS)!.length).toBeLessThanOrEqual(closedSize);
      await offlineRemount();
      expect(container.textContent).toContain('POS workspace');
      sessionStorage.setItem(key, before);
      await offlineRemount();
      expect(container.textContent).not.toContain('POS workspace');
    } finally {
      set.mockRestore();
    }
  });

  it.each([0, 1])('restarts validation overtaken by a retired close with capture=%i', async capture => {
    state.profile.ury_offline_capture = capture;
    vi.stubGlobal('BroadcastChannel', undefined);
    vi.mocked(checkPOSOpening).mockResolvedValueOnce({ message: [opening] });
    let finish!: (response: { message: string }) => void;
    vi.mocked(validatePOSClose).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await render();
    expect(validatePOSClose).toHaveBeenCalledTimes(1);
    const dispatch = vi.spyOn(window, 'dispatchEvent').mockReturnValue(true);
    try {
      await revokeConfirmedOpening('closer', opening.name);
      await reconcileOnlineOpening(opening.name, openingRevocationSnapshot(), () => true);
    } finally {
      dispatch.mockRestore();
    }
    await act(async () => finish({ message: 'Success' }));
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('POS workspace');
    expect(sessionStorage.getItem(key)).toBeNull();
  });

  it.each(['own', 'paired'])('accepts a Desk-reopened %s till and honors its second close in the same millisecond', async source => {
    vi.useFakeTimers({ toFake: ['Date'] });
    try {
      await revokeConfirmedOpening('closer', 'OTHER');
      await revokeConfirmedOpening('closer', opening.name);
      if (source === 'own') vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
      else vi.stubGlobal('floor_pad', { paired: true, till_open: true });
      await render();
      expect(container.textContent).toContain('POS workspace');
      expect(isOpeningRevoked(opening.name)).toBe(false);
      expect(isOpeningRevoked('OTHER')).toBe(true);
      expect(readConfirmedOpening(key)?.name).toBe(opening.name);
      await act(async () => revokeConfirmedOpening('closer', opening.name));
      expect(container.textContent).not.toContain('POS workspace');
      expect(isOpeningRevoked(opening.name)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(['own', 'paired'])('retries a %s lookup overtaken by another close of the same ID', async source => {
    vi.stubGlobal('BroadcastChannel', undefined);
    await revokeConfirmedOpening('closer', opening.name);
    let finish!: () => void;
    if (source === 'own') {
      vi.mocked(checkPOSOpening).mockImplementationOnce(() => new Promise(resolve => {
        finish = () => resolve({ message: [opening] });
      }));
    } else {
      vi.stubGlobal('floor_pad', { paired: true, till_open: true });
      vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }))
        .mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve(asContext(context)); }));
    }
    await render();
    const dispatch = vi.spyOn(window, 'dispatchEvent').mockReturnValue(true);
    try {
      await revokeConfirmedOpening('closer', opening.name);
    } finally {
      dispatch.mockRestore();
    }
    await act(async () => finish());
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('POS workspace');
    expect(isOpeningRevoked(opening.name)).toBe(true);
  });

  it('keeps desktop Continue admission across equivalent offline capture values', async () => {
    await render();
    await act(async () => continueButton().click());
    expect(container.textContent).toContain('POS workspace');
    for (const enabled of ['1', true]) {
      state.profile = { ...state.profile, ury_offline_capture: enabled };
      await render();
      expect(container.textContent).toContain('POS workspace');
      expect(checkPOSOpening).toHaveBeenCalledTimes(1);
    }
    state.profile = { ...state.profile, ury_offline_capture: 0 };
    await render();
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
    continueButton();
  });

  it('leaves online-admitted billing when disconnected across the cutoff', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-11-20T04:58:00Z'));
      vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
      vi.mocked(validatePOSClose).mockResolvedValue({
        message: 'Success', business_day_end_ms: Date.parse('2026-11-20T05:00:00Z'),
      });
      await render('/register');
      expect(container.textContent).toContain('POS workspace');
      vi.mocked(checkPOSOpening).mockRejectedValue(new TypeError('Failed to fetch'));
      await act(async () => vi.advanceTimersByTimeAsync(180000));
      expect(container.textContent).not.toContain('POS workspace');
      expect(readConfirmedOpening(key)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('evicts mounted offline billing at the daily close cutoff', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date('2026-11-20T04:58:00Z'));
      vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
      vi.mocked(validatePOSClose).mockResolvedValue({
        message: 'Success', business_day_end_ms: Date.parse('2026-11-20T05:00:00Z'),
      });
      await render();
      vi.setSystemTime(new Date('2026-11-20T04:59:00Z'));
      await offlineRemount();
      expect(container.textContent).toContain('POS workspace');
      await act(async () => vi.advanceTimersByTimeAsync(120000));
      expect(container.textContent).not.toContain('POS workspace');
      continueButton();
    } finally {
      vi.useRealTimers();
    }
  });

  it('evicts mounted offline billing when normal close records prune its history', async () => {
    vi.stubGlobal('BroadcastChannel', undefined);
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    await offlineRemount();
    for (let i = 0; i < 51; i++) {
      expect(container.textContent).toContain('POS workspace');
      await act(async () => revokeConfirmedOpening('closer', 'sibling-' + i));
      const newValue = localStorage.getItem(REVOCATIONS)!;
      expect(JSON.parse(newValue).prunedThroughSeq).toBe(i === 50 ? 1 : 0);
      await act(async () => {
        window.dispatchEvent(new StorageEvent('storage', { key: REVOCATIONS, newValue }));
      });
    }
    expect(readConfirmedOpening(key)).toBeNull();
    expect(container.textContent).not.toContain('POS workspace');
  });

  it.each([REVOCATIONS, null])('rechecks a mounted offline tab after storage removal (%s)', async eventKey => {
    vi.stubGlobal('BroadcastChannel', undefined);
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    const closer = 'other-cashier';
    await writeConfirmedOpening('ury_offline_opening:' + closer, opening, () => true);
    vi.mocked(checkPOSOpening).mockRejectedValue(new TypeError('Failed to fetch'));
    const dispatch = vi.spyOn(window, 'dispatchEvent').mockReturnValue(true);
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('Full', 'QuotaExceededError');
    });
    try {
      await revokeConfirmedOpening(closer, opening.name);
      expect(set).toHaveBeenCalledTimes(2);
    } finally {
      dispatch.mockRestore();
      set.mockRestore();
    }
    expect(localStorage.getItem(REVOCATIONS)).toBeNull();
    vi.mocked(checkPOSOpening).mockClear();
    await act(async () => { window.dispatchEvent(new StorageEvent('storage', { key: eventKey, newValue: null })); });
    expect.soft(checkPOSOpening).toHaveBeenCalled();
    expect.soft(sessionStorage.getItem(key)).toBeNull();
    expect(container.textContent).not.toContain('POS workspace');
  });

  it.each([
    ['04:59', '05:00', '05:01', false],
    ['05:01', '05:00', '05:30', true],
  ] as const)('checks the business-day end on offline reload at %s', async (live, cutoff, offline, admitted) => {
    const time = (day: number, clock: string) => Date.parse(`2026-11-${day}T${clock}:00Z`);
    vi.useFakeTimers({ toFake: ['Date'] });
    try {
      vi.setSystemTime(time(20, live));
      vi.stubGlobal('floor_pad', { paired: true, till_open: true });
      const response = { message: 'Success', business_day_end_ms: time(admitted ? 21 : 20, cutoff) };
      vi.mocked(validatePOSClose).mockResolvedValue(response);
      await render();
      expect(container.textContent).toContain('POS workspace');
      vi.setSystemTime(time(20, offline));
      await offlineRemount();
      expect(container.textContent.includes('POS workspace')).toBe(admitted);
    } finally {
      vi.useRealTimers();
    }
  });

  it('rejects an opening closed and pruned during the live check', async () => {
    vi.stubGlobal('BroadcastChannel', undefined);
    let finish!: (response: { message: typeof opening[] }) => void;
    vi.mocked(checkPOSOpening).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await render();
    const dispatch = vi.spyOn(window, 'dispatchEvent').mockReturnValue(true);
    try {
      await revokeConfirmedOpening('closer', opening.name);
      for (let i = 0; i < 50; i++) await revokeConfirmedOpening('closer', 'later-' + i);
    } finally {
      dispatch.mockRestore();
    }
    await act(async () => finish({ message: [opening] }));
    expect(container.textContent).not.toContain('POS workspace');
    expect(sessionStorage.getItem(key)).toBeNull();
  });

  it('rejects a daily-close confirmation with no server cutoff offline', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Success' });
    await render();
    expect(container.textContent).toContain('POS workspace');
    await offlineRemount();
    expect(container.textContent).not.toContain('POS workspace');
  });

  it('keeps a confirmation made exactly at the discarded close sequence', async () => {
    vi.stubGlobal('BroadcastChannel', undefined);
    await writeConfirmedOpening('earlier', { ...opening, name: 'C' }, () => true);
    await revokeConfirmedOpening('closer', 'X');
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    const original = Storage.prototype.setItem;
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k, v) {
      if (this === localStorage && k === REVOCATIONS && v.startsWith('{')) throw new DOMException('Full', 'QuotaExceededError');
      original.call(this, k, v);
    });
    try {
      for (const [id, watermark] of [['B', 1], ['Y', 2]] as const) {
        await act(async () => revokeConfirmedOpening('closer', id));
        const newValue = localStorage.getItem(REVOCATIONS)!;
        expect(JSON.parse(newValue).slice(1)).toEqual([watermark + 1, id, watermark]);
        await act(async () => { window.dispatchEvent(new StorageEvent('storage', { key: REVOCATIONS, newValue })); });
        expect(readConfirmedOpening('earlier')).toBeNull();
        expect.soft(readConfirmedOpening(key)?.name).toBe(id === 'B' ? opening.name : undefined);
        expect.soft(container.textContent.includes('POS workspace')).toBe(id === 'B');
      }
    } finally {
      set.mockRestore();
    }
  });

  it('checks the paired opening again when the operator finishes the checklist', async () => {
    vi.stubGlobal('floor_pad', { paired: true, till_open: true });
    vi.mocked(getChecklist).mockResolvedValueOnce({ items: [], logName: 'LOG-1', logStatus: 'Pending', blockedBy: null });
    await render();
    expect(container.textContent).toContain('Finish opening checklist');
    expect(getPOSOpeningContext).toHaveBeenCalledWith(opening.pos_profile);
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }));
    await act(async () => completeChecklist());
    expect.soft(container.textContent).toContain('Open POS Session');
    expect.soft(container.textContent).not.toContain('POS workspace');
    expect.soft(sessionStorage.getItem(key)).toBeNull();
  });

  it('rechecks an admitted online-only register after an anonymous compact close', async () => {
    state.profile.ury_offline_capture = 0;
    const oldValue = JSON.stringify(['epoch', 1]);
    const newValue = JSON.stringify(['epoch', 2]);
    localStorage.setItem(REVOCATIONS, oldValue);
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    expect(sessionStorage.getItem(key)).toBeNull();

    vi.mocked(checkPOSOpening).mockClear().mockResolvedValue({ message: [] });
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }));
    localStorage.setItem(REVOCATIONS, newValue);
    await act(async () => {
      window.dispatchEvent(new StorageEvent('storage', { key: REVOCATIONS, oldValue, newValue }));
    });
    expect(checkPOSOpening).toHaveBeenCalledTimes(1);
    expect(container.textContent).not.toContain('POS workspace');
    expect(container.textContent).toContain('Open POS Session');
  });

  it('rechecks offline admission when capture is disabled on the refreshed profile', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    await offlineRemount();
    expect(container.textContent).toContain('POS workspace');
    vi.mocked(checkPOSOpening).mockClear();
    state.profile = { ...state.profile, ury_offline_capture: 0 };
    await render();
    expect(checkPOSOpening).toHaveBeenCalled();
    expect(container.textContent).not.toContain('POS workspace');
  });

  it.each([
    { closed: 'other-opening', prune: false, retained: true },
    { closed: opening.name, prune: false, retained: false },
    { closed: 'other-opening', prune: true, retained: false },
  ])('handles a compact close of $closed with pruned history $prune', async ({ closed, prune, retained }) => {
    vi.stubGlobal('BroadcastChannel', undefined);
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    if (prune) await revokeConfirmedOpening('other-cashier', 'older-close');
    const original = Storage.prototype.setItem;
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k, v) {
      if (this === localStorage && k === REVOCATIONS && v.startsWith('{')) throw new DOMException('Full', 'QuotaExceededError');
      original.call(this, k, v);
    });
    const dispatch = vi.spyOn(window, 'dispatchEvent').mockReturnValue(true);
    try {
      await revokeConfirmedOpening('other-cashier', closed);
    } finally {
      dispatch.mockRestore();
      set.mockRestore();
    }
    const newValue = localStorage.getItem(REVOCATIONS);
    expect(newValue).toBeTruthy();
    await act(async () => { window.dispatchEvent(new StorageEvent('storage', { key: REVOCATIONS, newValue })); });
    expect.soft(container.textContent.includes('POS workspace')).toBe(retained);
    expect.soft(readConfirmedOpening(key)?.name).toBe(retained ? opening.name : undefined);
  });

  it('rejects a stale desktop Continue after another cashier closes the opening', async () => {
    await render();
    const button = continueButton();
    await act(async () => revokeConfirmedOpening('other-cashier', opening.name));
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }));
    await act(async () => button.click());
    expect(container.textContent).not.toContain('POS workspace');
    expect(container.textContent).toContain('Open POS Session');
  });

  it('rechecks the live desktop opening even when no close notification arrived', async () => {
    await render();
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, occupied_entry: null }));
    await act(async () => continueButton().click());
    expect(container.textContent).toContain('Open POS Session');
    expect(container.textContent).not.toContain('POS workspace');
  });

  it('refuses an offline confirmation after its close has been pruned', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(sessionStorage.getItem(key)).toBeTruthy();
    await act(async () => root.unmount());
    root = createRoot(container);
    const now = vi.spyOn(Date, 'now').mockReturnValue(100);
    try {
      await revokeConfirmedOpening('other-cashier', opening.name);
    } finally {
      now.mockRestore();
    }
    for (let i = 0; i < 55; i++) await revokeConfirmedOpening('other-cashier', 'later-' + i);
    vi.mocked(checkPOSOpening).mockRejectedValue(new TypeError('Failed to fetch'));
    await render();
    expect(container.textContent).not.toContain('POS workspace');
  });

  it('evicts an admitted sibling through the channel when every storage write fails', async () => {
    const peers = new Set<Channel>();
    class Channel extends EventTarget {
      constructor(readonly name: string) { super(); peers.add(this); }
      postMessage(data: unknown) {
        for (const peer of peers) if (peer !== this && peer.name === this.name)
          peer.dispatchEvent(new MessageEvent('message', { data }));
      }
      close() { peers.delete(this); }
    }
    vi.stubGlobal('BroadcastChannel', Channel);
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
    await render();
    expect(container.textContent).toContain('POS workspace');
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('Full', 'QuotaExceededError');
    });
    const dispatch = vi.spyOn(window, 'dispatchEvent').mockReturnValue(true);
    try {
      await act(async () => revokeConfirmedOpening('other-cashier', 'unrelated-opening'));
      expect(container.textContent).toContain('POS workspace');
      await act(async () => revokeConfirmedOpening('other-cashier', opening.name));
    } finally {
      dispatch.mockRestore();
      set.mockRestore();
    }
    expect.soft(sessionStorage.getItem(key)).toBeNull();
    expect.soft(container.textContent).not.toContain('POS workspace');
    await offlineRemount();
    expect(container.textContent).not.toContain('POS workspace');
  });
});

describe('cross-profile admission', () => {
  const elsewhere = { ...opening, name: 'OPEN-2', pos_profile: 'POS-2' };

  it('checks the selected profile for daily close before offering the other session on load', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValue({ message: [elsewhere] });
    vi.mocked(getPOSOpeningContext).mockResolvedValue(asContext({ ...context, daily_close_pending: true }));
    await render('/register');
    expect(container.textContent).toContain("Yesterday's session was never closed");
    expect(container.textContent).not.toMatch(/Open Session Elsewhere|Continue to POS|POS workspace/i);
    expect(getPOSOpeningContext).toHaveBeenCalledWith(opening.pos_profile);
  });

  it('continues on the shared till chosen in the desktop profile dropdown', async () => {
    const profiles = [{ name: opening.pos_profile }, { name: elsewhere.pos_profile }];
    vi.mocked(getPOSOpeningContext).mockImplementation(async profile => asContext({
      ...context, allowed_profiles: profiles, selected_profile: profile || opening.pos_profile,
      occupied_entry: profile === elsewhere.pos_profile ? { ...context.occupied_entry, name: elsewhere.name } : null,
    }));
    const original = state.profile;
    state.switchOutlet.mockImplementation(async name => { state.profile = { ...original, name }; });
    try {
      await render('/register');
      const select = container.querySelector('select')!;
      await act(async () => {
        select.value = elsewhere.pos_profile;
        select.dispatchEvent(new Event('change', { bubbles: true }));
      });
      vi.mocked(getPOSOpeningContext).mockClear();
      await act(async () => continueButton().click());
      await render('/register');
      expect(getPOSOpeningContext).toHaveBeenCalledWith(elsewhere.pos_profile);
      expect(state.profile.name).toBe(elsewhere.pos_profile);
      expect(validatePOSClose).toHaveBeenLastCalledWith(elsewhere.pos_profile);
      expect(container.textContent).toContain('POS workspace');
    } finally {
      state.profile = original;
      state.switchOutlet.mockReset();
    }
  });

  it('rechecks the selected till after the other session closes in another tab', async () => {
    vi.mocked(checkPOSOpening).mockResolvedValueOnce({ message: [elsewhere] });
    await render('/register');
    expect(container.textContent).toMatch(/Open Session Elsewhere/i);
    await act(async () => {
      window.dispatchEvent(new StorageEvent('storage', {
        key: REVOCATIONS, newValue: JSON.stringify({ entries: [{ id: elsewhere.name }] }),
      }));
    });
    expect(container.textContent).not.toMatch(/Open Session Elsewhere/i);
    expect(checkPOSOpening).toHaveBeenCalledTimes(2);
    continueButton();
  });
});
