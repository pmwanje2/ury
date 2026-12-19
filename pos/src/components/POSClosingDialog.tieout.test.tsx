import 'fake-indexeddb/auto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { call, db, shouldMaskAmounts } from '@ury/core';
import { initI18n } from '../i18n';
import en from '../i18n/locales/en.json';
import fr from '../i18n/locales/fr.json';
import es from '../i18n/locales/es.json';
import ar from '../i18n/locales/ar.json';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import { validateClosing, type ClosingValidationInput } from '../lib/pos-closing-validation';
import type { POSClosingInvoice } from '../lib/pos-closing-api';
import POSClosingDialog from './POSClosingDialog';

const VENDOR_RE = /\b(?:ERPNext|Frappe|URY|Kamra|SAP|HUF|Tridz|HeyKoala|BuildSuite)\b/i;

const PR4_LOCALE_KEYS = [
  'on_account',
  'tieout_title',
  'tieout_tenders_value',
  'tieout_on_account_value',
  'tieout_return_ar_value',
  'tieout_write_off_value',
  'tieout_sales_value',
  'tieout_balanced',
  'tieout_unbalanced',
  'tieout_on_account_hint',
  'tieout_zero_value_checks',
  'no_tenders_on_account_notice',
  'no_tenders_blind_notice',
  'preflight_blocker_title',
  'preflight_warning_title',
  'preflight_blocked_hint',
] as const;

type ConsolidationIssueFixture = {
  code: string;
  severity: 'error' | 'warning';
  message: string;
  remediation?: string;
};

interface TieOutFixtureOptions {
  invoices: Array<
    POSClosingInvoice & {
      rounded_total?: number;
      paid_amount?: number;
      is_return?: number;
      write_off_amount?: number;
    }
  >;
  openingBalances?: Array<{ mode_of_payment: string; opening_amount: number }>;
  paymentModes?: string[];
  blind?: boolean;
  serverBlind?: boolean;
  roleMasked?: boolean;
  tolerance?: number | null;
  consolidationIssues?: ConsolidationIssueFixture[];
  submitError?: unknown;
}

const rootInit = useRootStore.getState();
const posInit = usePOSStore.getState();

function setupTieOutScenario(opts: TieOutFixtureOptions) {
  const blind = opts.blind ?? false;
  const serverBlind = opts.serverBlind ?? blind;
  const tolerance = opts.tolerance === undefined ? 5000 : opts.tolerance;
  const openingBalances = opts.openingBalances ?? [];
  const paymentModes = opts.paymentModes ?? [];

  useRootStore.setState({
    user: { name: 'cashier@example.com', full_name: 'Grace Cashier', roles: ['URY Cashier'] },
  });
  usePOSStore.setState({
    currency: 'UGX',
    paymentModes,
    posProfile: {
      name: 'Main Restaurant POS',
      company: 'Tankhill Hospitality Ltd',
      currency: 'UGX',
      owner: 'cashier@example.com',
      multiple_cashier: 0,
      custom_blind_cash_count: blind ? 1 : 0,
      over_short_tolerance: tolerance,
      role_masked_for_amounts: opts.roleMasked ? [{ role: 'URY Cashier' }] : [],
      payment_mode_meta: {
        Cash: { type: 'Cash', overtender_rule: 'Refuse' },
        'Credit Card': { type: 'Bank', overtender_rule: 'Refuse' },
      },
    } as unknown as ReturnType<typeof usePOSStore.getState>['posProfile'],
  });

  expect(shouldMaskAmounts(useRootStore.getState().user, usePOSStore.getState().posProfile)).toBe(
    Boolean(opts.roleMasked),
  );

  vi.spyOn(db, 'getDoc').mockResolvedValue({
    name: 'POS-OPE-2026-00031',
    balance_details: openingBalances,
  } as never);

  const createDocSpy = vi.spyOn(db, 'createDoc').mockResolvedValue({ name: 'POS-CLO-2026-00031' } as never);
  const updateDocSpy = vi.spyOn(db, 'updateDoc').mockResolvedValue({ name: 'POS-CLO-2026-00031' } as never);

  const getSpy = vi.spyOn(call, 'get').mockImplementation((method: string) => {
    if (method === 'ury.ury_pos.till_controls.list_open_tills' || method === 'ury.ury_pos.api.get_open_pos_opening_entries') {
      return Promise.resolve({
        message: [
          {
            name: 'POS-OPE-2026-00031',
            user: 'cashier@example.com',
            user_name: 'Grace Cashier',
            period_start_date: '2026-12-19 08:00:00',
            pos_profile: 'Main Restaurant POS',
            is_own: true,
          },
        ],
      });
    }
    if (method === 'ury.ury.api.ury_server_time.get_server_time') {
      return Promise.resolve({ message: '2026-12-19T23:15:00' });
    }
    if (method === 'ury.ury_pos.api.get_till_invoices') {
      return Promise.resolve({ message: opts.invoices });
    }
    if (method === 'ury.ury_pos.cash_movements.get_shift_cash_movement_totals') {
      return Promise.resolve({ message: { by_mode: {}, pending_count: 0 } });
    }
    if (method === 'ury.ury_pos.till_controls.get_till_close_preview') {
      return Promise.resolve({
        message: {
          pos_profile: 'Main Restaurant POS',
          pos_opening_entry: 'POS-OPE-2026-00031',
          opening_user: 'cashier@example.com',
          close_other: { is_other: false, solo: false, reason_required: false },
          blind_close: serverBlind,
          over_short_tolerance: tolerance,
          no_sale_count: 0,
          open_checks_count: 0,
          open_checks: [],
          pending_movements_count: 0,
          pending_movements: [],
          payment_rows: openingBalances.map((row) => ({
            mode_of_payment: row.mode_of_payment,
            is_cash: row.mode_of_payment === 'Cash',
            opening_amount: row.opening_amount,
            expected_amount: serverBlind ? null : row.opening_amount,
          })),
          consolidation_issues: opts.consolidationIssues ?? [],
        },
      });
    }
    if (method.endsWith('.get_till_close_status')) {
      return Promise.resolve({
        message: {
          pos_opening_entry: 'POS-OPE-2026-00031',
          opening_status: 'Closed',
          existing_closing: null,
        },
      });
    }
    if (method.endsWith('.get_shift_tip_declaration_rows')) {
      return Promise.resolve({ message: { require_tip_declaration: false, rows: [] } });
    }
    if (method === 'ury.ury_pos.api.get_checklist') {
      return Promise.resolve({ message: { log_status: 'Complete', items: [] } });
    }
    if (method === 'ury.ury_pos.override.list_approvers') {
      return Promise.resolve({ message: [{ user: 'manager@example.com', full_name: 'Alex Manager' }] });
    }
    if (method === 'ury.ury_pos.override.privilege_policy') {
      return Promise.resolve({ message: { may_perform: false, requires_reason: true } });
    }
    if (method === 'ury.ury_pos.override.list_reasons') {
      return Promise.resolve({ message: [] });
    }
    return Promise.resolve({ message: {} });
  });

  const postSpy = vi.spyOn(call, 'post').mockImplementation((method: string) => {
    if (method === 'ury.ury_pos.override.authorise') {
      return Promise.resolve({
        message: { token: 'mgr-pin-tok', approver: 'manager@example.com', approver_name: 'Alex Manager', expires_in: 120 },
      });
    }
    if (method === 'ury.ury_pos.till_controls.close_till_with_controls') {
      if (opts.submitError) return Promise.reject(opts.submitError);
      return Promise.resolve({ message: { name: 'POS-CLO-2026-00031', docstatus: 1 } });
    }
    if (method === 'ury.ury_pos.till_controls.force_close_till') {
      return Promise.resolve({ message: { name: 'POS-CLO-FORCE-1', docstatus: 1, force_closed: true } });
    }
    return Promise.resolve({ message: {} });
  });

  return { getSpy, postSpy, createDocSpy, updateDocSpy };
}

const TANKHILL_INVOICES = [
  {
    name: 'THI00272',
    grand_total: 0,
    rounded_total: 0,
    net_total: 0,
    total_qty: 1,
    paid_amount: 0,
    outstanding_amount: 0,
    change_amount: 0,
    account_for_change_amount: 'Cash - TH',
    is_return: 0,
    taxes: [],
    payments: [],
  },
  {
    name: 'THI00274',
    grand_total: 0,
    rounded_total: 0,
    net_total: 0,
    total_qty: 1,
    paid_amount: 0,
    outstanding_amount: 0,
    change_amount: 0,
    account_for_change_amount: 'Cash - TH',
    is_return: 0,
    taxes: [],
    payments: [],
  },
  {
    name: 'THI00275',
    grand_total: 64000,
    rounded_total: 64000,
    net_total: 54237,
    total_qty: 2,
    paid_amount: 64000,
    outstanding_amount: 0,
    change_amount: 0,
    account_for_change_amount: 'Cash - TH',
    is_return: 0,
    taxes: [],
    payments: [{ mode_of_payment: 'Credit Card', amount: 64000, account: 'Card - TH' }],
  },
  {
    name: 'THI00273',
    grand_total: 96000,
    rounded_total: 96000,
    net_total: 81356,
    total_qty: 3,
    paid_amount: 0,
    outstanding_amount: 96000,
    change_amount: 0,
    account_for_change_amount: 'Cash - TH',
    is_return: 0,
    taxes: [],
    payments: [],
  },
];

beforeEach(async () => {
  await initI18n('en');
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  useRootStore.setState(rootInit, true);
  usePOSStore.setState(posInit, true);
});

describe('POSClosingDialog — PR-4 Settlement Tie-Out, Return-AR, On-Account Unblock & Preflight', () => {
  it('renders the Tankhill Settlement Tie-Out Strip (64,000 + 96,000 = 160,000 Balanced + 2 zero-value checks) with styled On Account KPI and zero vendor names', async () => {
    setupTieOutScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [],
      paymentModes: ['Credit Card'],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const strip = await screen.findByTestId('pos-closing-tieout-strip');
    expect(strip).toBeVisible();
    expect(screen.getByTestId('pos-closing-tieout-tenders')).toHaveTextContent(/64,000/);
    expect(screen.getByTestId('pos-closing-tieout-on-account')).toHaveTextContent(/96,000/);
    expect(screen.getByTestId('pos-closing-tieout-grand-total')).toHaveTextContent(/160,000/);
    expect(screen.getByTestId('pos-closing-tieout-status')).toHaveAttribute('data-balanced', 'true');
    expect(screen.getByTestId('pos-closing-tieout-status')).toHaveTextContent(/Balanced/i);
    expect(screen.getByTestId('pos-closing-tieout-zero-value')).toHaveTextContent(/2/);
    expect(screen.getByTestId('pos-closing-tieout-on-account-hint')).toHaveTextContent(/1/);

    // On account KPI value must use the same heading typography as Grand Total
    const onAccountLabel = screen.getByText('On account');
    const onAccountValue = onAccountLabel.nextElementSibling;
    expect(onAccountValue).toHaveClass('text-lg', 'font-semibold');
    expect(onAccountValue).toHaveTextContent(/96,000/);

    // Zero vendor branding leaks in rendered text
    expect(document.body.textContent || '').not.toMatch(VENDOR_RE);
  });

  it('nets Return of On-Account invoice AR to 0 instead of overstating On Account (clamped outstanding_amount=0)', async () => {
    setupTieOutScenario({
      invoices: [
        TANKHILL_INVOICES[2], // Credit Card 64,000
        TANKHILL_INVOICES[3], // On Account 96,000
        {
          name: 'THI00273-RET',
          grand_total: -96000,
          rounded_total: -96000,
          net_total: -81356,
          total_qty: -3,
          paid_amount: 0,
          outstanding_amount: 0, // native POS clamps return outstanding_amount to 0
          change_amount: 0,
          account_for_change_amount: 'Cash - TH',
          is_return: 1,
          taxes: [],
          payments: [],
        },
      ],
      paymentModes: ['Credit Card'],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    await screen.findByTestId('pos-closing-tieout-strip');
    const onAccountValue = screen.getByText('On account').nextElementSibling;
    expect(onAccountValue).toHaveTextContent(/0/);
    expect(onAccountValue).not.toHaveTextContent(/96,000/);

    expect(screen.getByTestId('pos-closing-tieout-tenders')).toHaveTextContent(/64,000/);
    expect(screen.getByTestId('pos-closing-tieout-return-ar')).toHaveTextContent(/-.*96,000|96,000/);
    expect(screen.getByTestId('pos-closing-tieout-grand-total')).toHaveTextContent(/64,000/);
    expect(screen.getByTestId('pos-closing-tieout-status')).toHaveAttribute('data-balanced', 'true');
  });

  it('handles partial On-Account return and cash-refunded return without double-counting returns', async () => {
    setupTieOutScenario({
      invoices: [
        // Paid Cash sale 50,000 + full cash-refunded return -50,000 (AR effect must be 0)
        {
          name: 'INV-CASH-1',
          grand_total: 50000,
          rounded_total: 50000,
          net_total: 50000,
          total_qty: 1,
          paid_amount: 50000,
          outstanding_amount: 0,
          change_amount: 0,
          account_for_change_amount: 'Cash - TH',
          is_return: 0,
          taxes: [],
          payments: [{ mode_of_payment: 'Cash', amount: 50000, account: 'Cash - TH' }],
        },
        {
          name: 'INV-CASH-RET',
          grand_total: -50000,
          rounded_total: -50000,
          net_total: -50000,
          total_qty: -1,
          paid_amount: -50000,
          outstanding_amount: 0,
          change_amount: 0,
          account_for_change_amount: 'Cash - TH',
          is_return: 1,
          taxes: [],
          payments: [{ mode_of_payment: 'Cash', amount: -50000, account: 'Cash - TH' }],
        },
        // On-Account 96,000 + partial unrefunded return -40,000 => net AR 56,000
        TANKHILL_INVOICES[3],
        {
          name: 'THI00273-PARTIAL-RET',
          grand_total: -40000,
          rounded_total: -40000,
          net_total: -40000,
          total_qty: -1,
          paid_amount: 0,
          outstanding_amount: 0,
          change_amount: 0,
          account_for_change_amount: 'Cash - TH',
          is_return: 1,
          taxes: [],
          payments: [],
        },
      ],
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 10000 }],
      paymentModes: ['Cash'],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    await screen.findByTestId('pos-closing-tieout-strip');
    const onAccountValue = screen.getByText('On account').nextElementSibling;
    expect(onAccountValue).toHaveTextContent(/56,000/);
    expect(screen.getByTestId('pos-closing-tieout-tenders')).toHaveTextContent(/0/);
    expect(screen.getByTestId('pos-closing-tieout-grand-total')).toHaveTextContent(/56,000/);
    expect(screen.getByTestId('pos-closing-tieout-status')).toHaveAttribute('data-balanced', 'true');
  });

  it('includes write-off / rounding adjustments in the tie-out strip without false variance', async () => {
    setupTieOutScenario({
      invoices: [
        {
          name: 'INV-WO-1',
          grand_total: 10000,
          rounded_total: 10000,
          net_total: 10000,
          total_qty: 1,
          paid_amount: 9800,
          outstanding_amount: 0,
          write_off_amount: 200,
          change_amount: 0,
          account_for_change_amount: 'Cash - TH',
          is_return: 0,
          taxes: [],
          payments: [{ mode_of_payment: 'Cash', amount: 9800, account: 'Cash - TH' }],
        },
      ],
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 0 }],
      paymentModes: ['Cash'],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    await screen.findByTestId('pos-closing-tieout-strip');
    expect(screen.getByTestId('pos-closing-tieout-tenders')).toHaveTextContent(/9,800/);
    expect(screen.getByTestId('pos-closing-tieout-write-off')).toHaveTextContent(/200/);
    expect(screen.getByTestId('pos-closing-tieout-grand-total')).toHaveTextContent(/10,000/);
    expect(screen.getByTestId('pos-closing-tieout-status')).toHaveAttribute('data-balanced', 'true');
  });

  it('unblocks 100% On-Account shift close with zero tender rows and submits cleanly', async () => {
    const { postSpy } = setupTieOutScenario({
      invoices: [TANKHILL_INVOICES[3]], // 96,000 On Account only, payments=[]
      openingBalances: [],
      paymentModes: [],
      tolerance: 5000,
    });
    const onClosingSubmitted = vi.fn();

    render(<POSClosingDialog open onOpenChange={vi.fn()} onClosingSubmitted={onClosingSubmitted} />);

    const notice = await screen.findByTestId('pos-closing-non-tender-notice');
    expect(notice).toBeVisible();
    expect(screen.queryByText(/No invoices were found/i)).toBeNull();

    const submitBtn = screen.getByRole('button', { name: /^Close POS$/i });
    expect(submitBtn).toBeEnabled();

    fireEvent.click(submitBtn);
    fireEvent.click(await screen.findByRole('button', { name: /Yes, Close POS/i }));

    await waitFor(() =>
      expect(postSpy).toHaveBeenCalledWith(
        'ury.ury_pos.till_controls.close_till_with_controls',
        expect.objectContaining({
          pos_opening_entry: 'POS-OPE-2026-00031',
          counted_payments: [],
        }),
      ),
    );
    await waitFor(() => expect(onClosingSubmitted).toHaveBeenCalledOnce());
  });

  it('validateClosing accepts zero payment rows when invoiceCount > 0 and rejects when both are 0', () => {
    const base: ClosingValidationInput = {
      rowsCount: 0,
      soloCloseOther: false,
      closeOtherReason: null,
      cashierLabel: 'Grace',
      overShortRequired: false,
      overShortReason: '',
      overShortToleranceLabel: null,
      requireTipDeclaration: false,
      tipUsers: [],
      touchedTipUsers: new Set(),
      zeroRowsWithActivity: false,
      t: (key) => key,
    };

    expect(validateClosing({ ...base, invoiceCount: 1 } as ClosingValidationInput).isValid).toBe(true);
    expect(validateClosing({ ...base, invoiceCount: 0 } as ClosingValidationInput).isValid).toBe(false);
  });

  it.each([
    { label: 'profile blind_cash_count=1', blind: true, serverBlind: true, roleMasked: false },
    { label: 'server blind_close=true', blind: false, serverBlind: true, roleMasked: false },
    { label: 'role_masked_for_amounts', blind: false, serverBlind: false, roleMasked: true },
  ])('strictly hides the Settlement Tie-Out Strip and expected/AR totals under $label', async ({ blind, serverBlind, roleMasked }) => {
    setupTieOutScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 10000 }],
      paymentModes: ['Cash', 'Credit Card'],
      blind,
      serverBlind,
      roleMasked,
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    await screen.findByText('Cash');
    expect(screen.queryByTestId('pos-closing-tieout-strip')).toBeNull();
    const bodyText = document.body.textContent || '';
    expect(bodyText).not.toMatch(/64,000|96,000|160,000|64000|96000|160000/);
    expect(bodyText).not.toMatch(/Balanced|zero-value|complimentary/i);
  });

  it('renders consolidation_issues error blocker in MessageStrip, disables Close POS, and preserves Force Close', async () => {
    const { postSpy } = setupTieOutScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 10000 }],
      paymentModes: ['Cash', 'Credit Card'],
      consolidationIssues: [
        {
          code: 'POS-CLOSE-PERIOD-LOCKED',
          severity: 'error',
          message:
            '[POS-CLOSE-PERIOD-LOCKED] Accounting Period FY2026 is closed for Sales Invoice posting on 2026-12-19.',
          remediation: 'Ask finance or a manager to reopen the closed accounting period before closing.',
        },
      ],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const blocker = await screen.findByTestId('pos-closing-consolidation-issue-POS-CLOSE-PERIOD-LOCKED');
    expect(blocker).toHaveAttribute('data-severity', 'error');
    expect(blocker).toHaveAttribute('role', 'alert');
    expect(blocker).toHaveTextContent('[POS-CLOSE-PERIOD-LOCKED]');
    expect(blocker).toHaveTextContent(/Accounting Period FY2026 is closed/i);
    expect(blocker).toHaveTextContent(/reopen the closed accounting period/i);
    // Must not duplicate [POS-CLOSE-PERIOD-LOCKED] twice inside the banner
    expect(blocker.textContent?.match(/\[POS-CLOSE-PERIOD-LOCKED\]/g)?.length).toBe(1);

    // Standard Close POS is blocked
    const submitBtn = screen.getByRole('button', { name: /^Close POS$/i });
    expect(submitBtn).toBeDisabled();

    // Authorized Manager Force Close remains accessible & functional
    const forceToggle = screen.getByTestId('pos-closing-force-close-toggle');
    expect(forceToggle).toBeEnabled();
    fireEvent.click(forceToggle);
    fireEvent.change(screen.getByLabelText(/Force close reason/i), { target: { value: 'Night audit cutoff' } });
    fireEvent.click(screen.getByRole('button', { name: /Approve Force Close/i }));
    for (const digit of ['2', '4', '6', '8']) {
      fireEvent.click(await screen.findByRole('button', { name: digit }));
    }
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/i }));

    await waitFor(() =>
      expect(postSpy).toHaveBeenCalledWith(
        'ury.ury_pos.till_controls.force_close_till',
        expect.objectContaining({ pos_opening_entry: 'POS-OPE-2026-00031', reason: 'Night audit cutoff' }),
      ),
    );
  });

  it('renders consolidation_issues warning advisory without blocking Close POS', async () => {
    setupTieOutScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 10000 }],
      paymentModes: ['Cash', 'Credit Card'],
      consolidationIssues: [
        {
          code: 'POS-CLOSE-MOP-ACCOUNT',
          severity: 'warning',
          message: '[POS-CLOSE-MOP-ACCOUNT] Unused payment mode Mobile Money is missing a default account.',
          remediation: 'Configure an active company default account on each payment mode.',
        },
      ],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const advisory = await screen.findByTestId('pos-closing-consolidation-issue-POS-CLOSE-MOP-ACCOUNT');
    expect(advisory).toHaveAttribute('data-severity', 'warning');
    expect(advisory).toHaveAttribute('role', 'status');
    expect(advisory).toHaveTextContent('[POS-CLOSE-MOP-ACCOUNT]');
    expect(advisory).toHaveTextContent(/Configure an active company default account/i);

    expect(screen.getByRole('button', { name: /^Close POS$/i })).toBeEnabled();
  });

  it('shows blind-safe consolidation blocker in blind mode while hiding tie-out and amounts', async () => {
    setupTieOutScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 10000 }],
      paymentModes: ['Cash'],
      blind: true,
      serverBlind: true,
      consolidationIssues: [
        {
          code: 'POS-CLOSE-CHANGE-ACCOUNT',
          severity: 'error',
          message: '[POS-CLOSE-CHANGE-ACCOUNT] Cash change account configuration is incomplete for this till.',
          remediation: 'Ask a manager to verify Account for Change Amount before closing.',
        },
      ],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const blocker = await screen.findByTestId('pos-closing-consolidation-issue-POS-CLOSE-CHANGE-ACCOUNT');
    expect(blocker).toHaveTextContent('[POS-CLOSE-CHANGE-ACCOUNT]');
    expect(screen.getByRole('button', { name: /^Close POS$/i })).toBeDisabled();
    expect(screen.queryByTestId('pos-closing-tieout-strip')).toBeNull();
    expect(document.body.textContent || '').not.toMatch(/64,000|96,000|160,000/);
  });

  it('renders coded [POS-CLOSE-*] submit errors cleanly without stripping the code or leaking HTML markup', async () => {
    setupTieOutScenario({
      invoices: [TANKHILL_INVOICES[3]],
      openingBalances: [],
      paymentModes: [],
      submitError: {
        _server_messages: JSON.stringify([
          JSON.stringify({
            message:
              '<b>[POS-CLOSE-UNPAID-CONSOLIDATION]</b> Shift consolidation could not post an unpaid on-account invoice.<script>alert(1)</script>',
          }),
        ]),
      },
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    await screen.findByTestId('pos-closing-non-tender-notice');
    fireEvent.click(screen.getByRole('button', { name: /^Close POS$/i }));
    fireEvent.click(await screen.findByRole('button', { name: /Yes, Close POS/i }));

    const errorStrip = await screen.findByTestId('pos-closing-submit-error');
    expect(errorStrip).toHaveAttribute('role', 'alert');
    expect(errorStrip).toHaveAttribute('data-severity', 'error');
    expect(within(errorStrip).getByTestId('pos-closing-error-code')).toHaveTextContent(
      '[POS-CLOSE-UNPAID-CONSOLIDATION]',
    );
    expect(errorStrip).toHaveTextContent(/Shift consolidation could not post an unpaid on-account invoice/i);
    expect(errorStrip.innerHTML).not.toContain('<script');
    expect(errorStrip.textContent).not.toContain('<b>');
    expect(errorStrip.textContent).not.toContain('alert(1)');
  });

  it('renders Settlement Tie-Out Strip cleanly in Arabic (RTL) with zero English fallback keys', async () => {
    await initI18n('ar');
    setupTieOutScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [],
      paymentModes: ['Credit Card'],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const strip = await screen.findByTestId('pos-closing-tieout-strip');
    expect(strip.textContent).not.toContain('pos_closing.');
    expect(strip.textContent).not.toMatch(/\bBalanced\b|\bTendered\b|\bTotal Sales\b/);
    expect(strip).toHaveTextContent((ar.pos_closing as Record<string, string>).tieout_balanced);
  });

  it.each([
    ['en', en],
    ['fr', fr],
    ['es', es],
    ['ar', ar],
  ] as const)('ships all PR-4 pos_closing keys with matching placeholders and zero vendor names in %s', (_lang, catalog) => {
    const placeholders = (s: string) => (s.match(/\{\{\w+\}\}/g) ?? []).sort().join(',');
    const enSection = en.pos_closing as Record<string, string>;
    const section = catalog.pos_closing as Record<string, string>;

    for (const key of PR4_LOCALE_KEYS) {
      expect(section[key]?.trim(), `pos_closing.${key}`).toBeTruthy();
      expect(placeholders(section[key]), `placeholders for pos_closing.${key}`).toBe(
        placeholders(enSection[key] ?? ''),
      );
      expect(section[key], `white-label check for pos_closing.${key}`).not.toMatch(VENDOR_RE);
    }
  });
});
