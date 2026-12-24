import { getUserRoles } from '@ury/core';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { CloseBranchDayResult, CloseDayContext, CloseWindow } from '../../lib/dayClose';
import { departmentProfitabilityService } from '../../services/departmentProfitability';
import DayClosePage from './DayClosePage';
import { uryDashboardService } from '../../services/dashboard';

type ContextOverrides = Omit<Partial<CloseDayContext>, 'close_window'> & {
  close_window?: Partial<CloseWindow>;
};

function makeContext(overrides: ContextOverrides = {}): CloseDayContext {
  const baseWindow: CloseWindow = {
    state: 'eligible',
    expected_business_date: '2026-12-12',
    earliest_manual_close_time: '22:00',
    earliest_manual_close_at_local: '2026-12-12T22:00:00+03:00',
    earliest_manual_close_at_utc: '2026-12-12T19:00:00Z',
    cooldown_minutes: 120,
    cooldown_until_local: null,
    cooldown_until_utc: null,
    eligible_at_local: '2026-12-12T22:00:00+03:00',
    eligible_at_utc: '2026-12-12T19:00:00Z',
    seconds_until_eligible: 0,
    policy_source: 'default',
    recently_closed: false,
    recently_closed_window_minutes: 360,
    auto_audit_enabled: false,
    auto_audit_next_run_local: null,
    early_close_override_allowed: false,
    early_close_reason_codes: [
      { code: 'SEASONAL_SHUTDOWN', label: 'Seasonal / temporary closure' },
      { code: 'EMERGENCY_EARLY_CLOSE', label: 'Emergency / force majeure early close' },
      { code: 'PROPERTY_TRANSFER_CUTOVER', label: 'Ownership transfer / system cutover' },
      { code: 'AUDIT_CORRECTION_APPROVED', label: 'Finance-approved audit alignment' },
      { code: 'OTHER', label: 'Other (explain in rationale)' },
    ],
  };
  const { close_window, ...rest } = overrides;
  return {
    branch: 'Kozhikode',
    company: 'TestCompany',
    branch_timezone: 'Africa/Kampala',
    branch_date: '2026-12-12',
    branch_now: '2026-12-12T22:30:00+03:00',
    branch_now_utc: '2026-12-12T19:30:00Z',
    business_date: '2026-12-12',
    managed_by_hotel_audit: false,
    linked_property: null,
    hotel_audit_notice: null,
    last_closed_day: null,
    stuck_date: null,
    effective_floor_notice: null,
    ...rest,
    close_window: {
      ...baseWindow,
      ...(close_window || {}),
    },
  };
}

vi.mock('../../context/BranchContext', () => ({
  useBranchContext: () => ({
    activeBranchId: 'Kozhikode',
    selectedBranch: 'Kozhikode',
    activeBranch: { id: 'Kozhikode', name: 'Kozhikode' },
  }),
}));

vi.mock('@ury/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@ury/core')>();
  return {
    ...actual,
    call: vi.fn().mockImplementation(async (method: string) => {
      if (method === 'frappe.client.get_value') {
        return { message: { company: 'TestCompany' }, company: 'TestCompany' };
      }
      return { message: [] };
    }),
    getLoggedUser: vi.fn().mockResolvedValue('test@example.com'),
    getUserRoles: vi.fn().mockResolvedValue({ roles: ['System Manager'], full_name: 'Test User' }),
  };
});

vi.mock('@ury/ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@ury/ui')>();
  return {
    ...actual,
    showToast: {
      error: vi.fn(),
      success: vi.fn(),
      warning: vi.fn(),
      info: vi.fn(),
    },
  };
});

vi.mock('../../services/dashboard', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/dashboard')>();
  return {
    ...actual,
    uryDashboardService: {
      ...actual.uryDashboardService,
      getDailyPnlSummary: vi.fn().mockResolvedValue(null),
      getPlanStatus: vi.fn().mockResolvedValue(null),
      getCloseDayContext: vi.fn().mockImplementation(async () => makeContext()),
      closeBranchDay: vi.fn().mockResolvedValue({
        day_close: 'BDC-2026-12-12-Kozhikode',
        branch: 'Kozhikode',
        business_date: '2026-12-12',
        next_business_date: '2026-12-13',
        status: 'Completed',
      }),
      recoverStuckBranchBusinessDate: vi.fn().mockResolvedValue({
        ok: true,
        day_close: 'BDC-2026-12-12-Kozhikode',
        branch: 'Kozhikode',
        business_date: '2026-12-12',
        next_business_date: '2026-12-13',
      }),
      getCloseDayChecklist: vi.fn().mockResolvedValue({ items: ['void_review', 'void_dispositions'].map(key => ({
        key, label: key, count: 1, blocking: false, href: '/' + key,
      })), open_tills: [{
        name: 'OPEN-1', pos_profile: 'Till', user: 'jane', user_full_name: 'Jane', period_start_date: '2026-09-03 15:07:00',
        open_checks_count: 2, close_url: '/pos?close_opening=OPEN-1',
      }] }),
    },
  };
});

vi.mock('../../services/departmentProfitability', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/departmentProfitability')>();
  return {
    ...actual,
    departmentProfitabilityService: {
      ...actual.departmentProfitabilityService,
      getPlanVsActual: vi.fn().mockResolvedValue({ rows: [] }),
    },
  };
});

describe('DayClosePage', () => {
  beforeEach(() => {
    cleanup();
  });

  it('loads the checklist for a manager who also operates a till', async () => {
    vi.mocked(getUserRoles).mockResolvedValueOnce({ roles: ['URY Manager', 'URY Cashier'], full_name: 'Manager' });
    render(<DayClosePage />);
    expect(await screen.findByText('Jane')).toBeInTheDocument();
  });

  it('loads the operational checklist without a profitability request for a POS admin', async () => {
    vi.mocked(getUserRoles).mockResolvedValueOnce({ roles: ['URY Admin', 'URY Cashier'], full_name: 'Admin' });
    vi.mocked(departmentProfitabilityService.getPlanVsActual).mockClear();
    vi.mocked(uryDashboardService.getDailyPnlSummary).mockClear();
    render(<DayClosePage />);
    expect(await screen.findByText('Jane')).toBeInTheDocument();
    expect(departmentProfitabilityService.getPlanVsActual).not.toHaveBeenCalled();
    expect(uryDashboardService.getDailyPnlSummary).not.toHaveBeenCalled();
  });

  it('denies a cashier before loading the checklist', async () => {
    vi.mocked(getUserRoles).mockResolvedValueOnce({ roles: ['URY Cashier'], full_name: 'Cashier' });
    vi.mocked(uryDashboardService.getCloseDayChecklist).mockClear();
    render(<DayClosePage />);
    expect(await screen.findByTestId('close-day-denied')).toBeInTheDocument();
    expect(uryDashboardService.getCloseDayChecklist).not.toHaveBeenCalled();
  });

  it('renders without crashing', async () => {
    render(<DayClosePage />);
    await waitFor(() => {
      expect(screen.getByTestId('day-close-page')).toBeInTheDocument();
    }, { timeout: 5000 });
  });

  it('links to the exact open shift', async () => {
    render(<DayClosePage />);
    await screen.findByText(new Date(2026, 8, 3, 15, 7).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'}));
    expect(await screen.findByRole('link', {name: 'Close shift'})).toHaveAttribute('href', '/pos?close_opening=OPEN-1');
    await waitFor(() => {
      expect(screen.getByTestId('day-close-page')).toBeInTheDocument();
    }, { timeout: 5000 });
  });
});

it('links both advisory items with outstanding counts', async () => {
  cleanup();
  render(<DayClosePage />);
  for (const key of ['void_review', 'void_dispositions']) {
    expect(await screen.findByRole('link', {name: key})).toHaveAttribute('href', '/' + key);
    expect(screen.getByTestId('close-day-checklist-item-' + key)).toHaveTextContent('1 to review');
  }
});

it('shows Unavailable for a failed void review without displaying a zero total', async () => {
  cleanup();
  vi.mocked(uryDashboardService.getCloseDayChecklist).mockResolvedValueOnce({
    branch: 'Kozhikode', service_date: '2026-12-04', has_pos_profile: true,
    unposted_production_is_company_wide: false,
    items: [{key: 'void_review', label: 'Void review', count: 0, blocking: false, unavailable: true,
      total_void_value: 0, manager_pin_count: 0}],
  });
  render(<DayClosePage />);
  const review = await screen.findByTestId('close-day-checklist-item-void_review');
  expect(review).toHaveTextContent('Unavailable');
  expect(review).not.toHaveTextContent(/Clear|manager PIN approvals/);
});

describe('DayClosePage operational guardrails, CAS & Fiori dialogs', () => {
  beforeEach(() => {
    cleanup();
    vi.clearAllMocks();
    vi.mocked(getUserRoles).mockResolvedValue({ roles: ['System Manager'], full_name: 'Test User' });
    vi.mocked(uryDashboardService.getCloseDayContext).mockImplementation(async () => makeContext());
    vi.mocked(uryDashboardService.closeBranchDay).mockResolvedValue({
      day_close: 'BDC-2026-12-12-Kozhikode',
      branch: 'Kozhikode',
      business_date: '2026-12-12',
      next_business_date: '2026-12-13',
      status: 'Completed',
    });
  });

  it('uses server-authoritative closeContext.business_date instead of browser clock', async () => {
    vi.mocked(uryDashboardService.getCloseDayContext).mockResolvedValueOnce(
      makeContext({
        branch_date: '2026-12-12',
        business_date: '2026-12-10',
        close_window: { state: 'catching_up', expected_business_date: '2026-12-10' },
      }),
    );
    render(<DayClosePage />);
    expect(await screen.findByTestId('close-window-gate')).toBeInTheDocument();
    expect(screen.getByTestId('close-branch-day-button')).toHaveTextContent('2026-12-10');
    await waitFor(() => {
      expect(uryDashboardService.getCloseDayChecklist).toHaveBeenCalledWith('Kozhikode', '2026-12-10');
    });
  });

  it('renders RecentlyClosedStrip and early_blocked gate without override CTA for non-override role', async () => {
    vi.mocked(uryDashboardService.getCloseDayContext).mockResolvedValueOnce(
      makeContext({
        branch_now: '2026-12-12T03:05:00+03:00',
        business_date: '2026-12-12',
        last_closed_day: {
          day_close: 'BDC-2026-12-11-Kozhikode',
          business_date: '2026-12-11',
          status: 'Completed',
          run_trigger: 'Scheduled',
          closed_by: 'Administrator',
          closed_by_name: 'Automatic Day Close',
          closed_at_utc: '2026-12-12T00:00:00Z',
          closed_at_local: '2026-12-12T03:00:00+03:00',
          elapsed_minutes: 4,
          open_tills_count: 0,
          early_close_override: false,
        },
        close_window: {
          state: 'early_blocked',
          expected_business_date: '2026-12-12',
          earliest_manual_close_time: '22:00',
          eligible_at_local: '2026-12-12T22:00:00+03:00',
          cooldown_until_local: '2026-12-12T05:00:00+03:00',
          seconds_until_eligible: 68082,
          recently_closed: true,
          early_close_override_allowed: false,
        },
      }),
    );
    render(<DayClosePage />);
    const recentStrip = await screen.findByTestId('recently-closed-strip');
    expect(recentStrip).toHaveTextContent('2026-12-11');
    expect(recentStrip).toHaveTextContent('03:00');
    const primaryBtn = screen.getByTestId('close-branch-day-button');
    expect(primaryBtn).toBeDisabled();
    expect(primaryBtn).toHaveAttribute('aria-describedby', 'close-window-gate-message');
    expect(screen.queryByTestId('early-close-override-button')).not.toBeInTheDocument();
  });

  it('requires mandatory Cancel-focused ConfirmCloseDialog and prevents double-click duplicate calls', async () => {
    let resolveClose!: (value: CloseBranchDayResult) => void;
    const pendingClose = new Promise<CloseBranchDayResult>((res) => { resolveClose = res; });
    vi.mocked(uryDashboardService.closeBranchDay).mockReturnValueOnce(pendingClose);

    render(<DayClosePage />);
    const closeBtn = await screen.findByTestId('close-branch-day-button');
    expect(closeBtn).not.toBeDisabled();

    // Clicking primary CTA opens confirmation dialog — does NOT call closeBranchDay directly
    fireEvent.click(closeBtn);
    expect(uryDashboardService.closeBranchDay).not.toHaveBeenCalled();

    const dialog = await screen.findByTestId('confirm-close-dialog');
    const cancelBtn = screen.getByRole('button', { name: 'Cancel' });
    expect(document.activeElement).toBe(cancelBtn);

    const confirmBtn = screen.getByRole('button', { name: /Confirm & Close/i });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);

    expect(uryDashboardService.closeBranchDay).toHaveBeenCalledTimes(1);
    expect(uryDashboardService.closeBranchDay).toHaveBeenCalledWith(
      expect.objectContaining({
        branch: 'Kozhikode',
        expected_business_date: '2026-12-12',
      }),
    );

    resolveClose({
      day_close: 'BDC-2026-12-12-Kozhikode',
      branch: 'Kozhikode',
      business_date: '2026-12-12',
      next_business_date: '2026-12-13',
      status: 'Completed',
    });
    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
  });

  it('enforces 4-factor validation in EarlyCloseOverrideDialog for early_override_eligible', async () => {
    vi.mocked(uryDashboardService.getCloseDayContext).mockResolvedValueOnce(
      makeContext({
        branch_date: '2026-12-12',
        branch_now: '2026-12-12T03:05:00+03:00',
        business_date: '2026-12-12',
        close_window: {
          state: 'early_override_eligible',
          expected_business_date: '2026-12-12',
          seconds_until_eligible: 68082,
          early_close_override_allowed: true,
        },
      }),
    );
    render(<DayClosePage />);

    expect(await screen.findByTestId('close-branch-day-button')).toBeDisabled();
    const overrideTrigger = screen.getByTestId('early-close-override-button');
    fireEvent.click(overrideTrigger);

    const dialog = await screen.findByTestId('early-close-override-dialog');
    expect(dialog).toHaveTextContent('Future calendar date!');
    const submitBtn = screen.getByRole('button', { name: /Override & Close/i });
    expect(submitBtn).toBeDisabled();

    // Select reason, enter repetitive invalid rationale ("aaaaaaaaaaaaaaa"), matching date -> still disabled
    fireEvent.change(screen.getByLabelText(/Reason code/i), { target: { value: 'EMERGENCY_EARLY_CLOSE' } });
    fireEvent.change(screen.getByLabelText(/Written rationale/i), { target: { value: 'aaaaaaaaaaaaaaa' } });
    fireEvent.change(screen.getByLabelText(/Confirm target business date/i), { target: { value: '2026-12-12' } });
    expect(submitBtn).toBeDisabled();

    // Substantive rationale >= 15 chars with >= 3 distinct alnum -> enabled!
    fireEvent.change(screen.getByLabelText(/Written rationale/i), {
      target: { value: 'Utility outage closed kitchen early with GM sign-off.' },
    });
    expect(submitBtn).not.toBeDisabled();

    fireEvent.click(submitBtn);
    await waitFor(() => {
      expect(uryDashboardService.closeBranchDay).toHaveBeenCalledWith(
        expect.objectContaining({
          branch: 'Kozhikode',
          expected_business_date: '2026-12-12',
          early_close_override: 1,
          early_close_reason_code: 'EMERGENCY_EARLY_CLOSE',
          early_close_rationale: 'Utility outage closed kitchen early with GM sign-off.',
          confirm_business_date: '2026-12-12',
        }),
      );
    });
  });

  it('opens StaleDateConflictDialog on FIN-DAYCLOSE-002 and reloads authoritative date', async () => {
    vi.mocked(uryDashboardService.getCloseDayContext)
      .mockResolvedValueOnce(
        makeContext({
          business_date: '2026-12-11',
          close_window: { state: 'catching_up', expected_business_date: '2026-12-11' },
        }),
      )
      .mockResolvedValueOnce(
        makeContext({
          business_date: '2026-12-12',
          close_window: { state: 'early_blocked', expected_business_date: '2026-12-12', recently_closed: true },
        }),
      );

    vi.mocked(uryDashboardService.closeBranchDay).mockRejectedValueOnce({
      day_close_refusal: {
        rule_id: 'FIN-DAYCLOSE-002',
        reason_code: 'FIN-DAYCLOSE-DATE-CONFLICT',
        stage: 'optimistic_lock_conflict',
        recoverable: true,
        retryable: false,
        message: 'FIN-DAYCLOSE-002: Business date 2026-12-11 was already closed.',
        expected: {
          current_business_date: '2026-12-12',
          closed_trigger: 'Scheduled',
          closed_at_local: '2026-12-12T03:00:00+03:00',
        },
        last_closed_day: {
          day_close: 'BDC-2026-12-11-Kozhikode',
          business_date: '2026-12-11',
          status: 'Completed',
          run_trigger: 'Scheduled',
          closed_by_name: 'Automatic Day Close',
          closed_at_local: '2026-12-12T03:00:00+03:00',
          elapsed_minutes: 4,
          open_tills_count: 0,
          early_close_override: false,
        },
      },
    });

    render(<DayClosePage />);
    fireEvent.click(await screen.findByTestId('close-branch-day-button'));
    fireEvent.click(await screen.findByRole('button', { name: /Confirm & Close/i }));

    const conflict = await screen.findByTestId('stale-date-conflict-dialog');
    expect(conflict).toHaveTextContent('2026-12-11');
    expect(conflict).toHaveTextContent('2026-12-12');
    const reloadBtn = screen.getByRole('button', { name: /Reload \(2026-12-12\)/i });
    fireEvent.click(reloadBtn);

    await waitFor(() => {
      expect(screen.queryByTestId('stale-date-conflict-dialog')).not.toBeInTheDocument();
    });
    expect(screen.getByTestId('close-branch-day-button')).toBeDisabled();
  });

  it('shows FIN-DAYCLOSE-007 busy banner on lock contention and handles future_blocked / stuck_date', async () => {
    vi.mocked(uryDashboardService.closeBranchDay).mockRejectedValueOnce({
      day_close_refusal: {
        rule_id: 'FIN-DAYCLOSE-007',
        reason_code: 'FIN-DAYCLOSE-LOCK-BUSY',
        stage: 'optimistic_lock_conflict',
        recoverable: true,
        retryable: true,
        message: 'FIN-DAYCLOSE-007: Another day-close operation is in progress.',
        expected: { retry_after_ms: 3000 },
      },
    });

    render(<DayClosePage />);
    fireEvent.click(await screen.findByTestId('close-branch-day-button'));
    fireEvent.click(await screen.findByRole('button', { name: /Confirm & Close/i }));
    expect(await screen.findByTestId('close-day-lock-busy-banner')).toBeInTheDocument();

    cleanup();
    vi.mocked(uryDashboardService.getCloseDayContext).mockResolvedValueOnce(
      makeContext({
        branch_date: '2026-12-12',
        business_date: '2026-12-13',
        close_window: {
          state: 'future_blocked',
          expected_business_date: '2026-12-13',
          early_close_override_allowed: false,
        },
      }),
    );
    render(<DayClosePage />);
    expect(await screen.findByTestId('close-branch-day-button')).toBeDisabled();
    expect(screen.queryByTestId('early-close-override-button')).not.toBeInTheDocument();

    cleanup();
    vi.mocked(uryDashboardService.getCloseDayContext).mockResolvedValueOnce(
      makeContext({
        business_date: '2026-12-12',
        stuck_date: { day_close: 'BDC-2026-12-12-Kozhikode', status: 'Completed', business_date: '2026-12-12' },
        close_window: { state: 'stuck_date', expected_business_date: '2026-12-12' },
      }),
    );
    render(<DayClosePage />);
    const recoverBtn = await screen.findByTestId('recover-stuck-date-button');
    fireEvent.click(recoverBtn);
    await waitFor(() => {
      expect(uryDashboardService.recoverStuckBranchBusinessDate).toHaveBeenCalledWith('Kozhikode', '2026-12-12');
    });
  });

  it('parses FIN-DAYCLOSE-001..009 from day_close_refusal, _server_messages, and exc', async () => {
    const mod = await import('../../lib/dayClose');

    const direct = mod.parseDayCloseRefusal({
      response: {
        data: {
          day_close_refusal: {
            rule_id: 'FIN-DAYCLOSE-003',
            reason_code: 'FIN-DAYCLOSE-EARLY-BLOCKED',
            stage: 'controller_validate',
            recoverable: false,
            retryable: false,
            message: 'FIN-DAYCLOSE-003: Too early.',
          },
        },
      },
    });
    expect(direct?.rule_id).toBe('FIN-DAYCLOSE-003');
    expect(direct?.recoverable).toBe(false);

    const fromServerMessages = mod.parseDayCloseRefusal({
      _server_messages: JSON.stringify([
        JSON.stringify({ message: 'FIN-DAYCLOSE-009: Confirm target business date 2026-12-12.' }),
      ]),
    });
    expect(fromServerMessages?.rule_id).toBe('FIN-DAYCLOSE-009');
    expect(fromServerMessages?.reason_code).toBe('FIN-DAYCLOSE-CONFIRM-MISMATCH');

    const fromExc = mod.parseDayCloseRefusal({
      exc: JSON.stringify(['Traceback...\nfrappe.exceptions.PermissionError: FIN-DAYCLOSE-004: Override denied']),
    });
    expect(fromExc?.rule_id).toBe('FIN-DAYCLOSE-004');
    expect(fromExc?.reason_code).toBe('FIN-DAYCLOSE-OVERRIDE-DENIED');
    expect(fromExc?.stage).toBe('permission_doctype');
  });
});
