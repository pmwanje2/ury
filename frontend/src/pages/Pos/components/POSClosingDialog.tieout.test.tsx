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
import * as checklistApi from '../../../lib/pos/checklist-api';
import * as posClosingApi from '../lib/pos-closing-api';
import POSClosingDialog from './POSClosingDialog';

const VENDOR_RE = /\b(?:ERPNext|Frappe|URY|Kamra|SAP|HUF|Tridz|HeyKoala|BuildSuite)\b/i;

const PR4_FRONTEND_LOCALE_KEYS = [
  'title',
  'description',
  'loading',
  'no_open_entry',
  'period_start',
  'period_end',
  'grand_total',
  'net_total',
  'total_qty',
  'total_invoices',
  'no_invoices',
  'submitting',
  'submit',
  'submit_failed',
  'load_failed',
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

const rootInit = useRootStore.getState();
const posInit = usePOSStore.getState();

function setupFrontendScenario(opts: {
  invoices: typeof TANKHILL_INVOICES;
  openingBalances?: Array<{ mode_of_payment: string; opening_amount: number }>;
  blind?: boolean;
  serverBlind?: boolean;
  roleMasked?: boolean;
  consolidationIssues?: Array<{
    code: string;
    severity: 'error' | 'warning';
    message: string;
    remediation?: string;
  }>;
  submitError?: unknown;
}) {
  const blind = opts.blind ?? false;
  const serverBlind = opts.serverBlind ?? blind;
  const openingBalances = opts.openingBalances ?? [];

  useRootStore.setState({
    user: { name: 'cashier@example.com', full_name: 'Grace Cashier', roles: ['URY Cashier'] },
  });
  usePOSStore.setState({
    currency: 'UGX',
    posProfile: {
      name: 'Main Restaurant POS',
      company: 'Tankhill Hospitality Ltd',
      currency: 'UGX',
      owner: 'cashier@example.com',
      multiple_cashier: 0,
      custom_blind_cash_count: blind ? 1 : 0,
      role_masked_for_amounts: opts.roleMasked ? [{ role: 'URY Cashier' }] : [],
    } as unknown as ReturnType<typeof usePOSStore.getState>['posProfile'],
  });

  vi.spyOn(posClosingApi, 'getOpenPosOpeningEntries').mockResolvedValue([
    {
      name: 'POS-OPE-2026-00031',
      user: 'cashier@example.com',
      period_start_date: '2026-12-19 08:00:00',
      pos_profile: 'Main Restaurant POS',
    },
  ]);
  vi.spyOn(posClosingApi, 'getMainCashierPosInvoices').mockResolvedValue(opts.invoices as never);
  const createSpy = vi
    .spyOn(posClosingApi, 'createPosClosingEntry')
    .mockResolvedValue({ name: 'POS-CLO-2026-00031' });
  const submitSpy = vi.spyOn(posClosingApi, 'submitPosClosingEntry').mockImplementation(async () => {
    if (opts.submitError) throw opts.submitError;
    return { name: 'POS-CLO-2026-00031' };
  });
  vi.spyOn(checklistApi, 'getChecklist').mockResolvedValue({
    logStatus: 'Complete',
    logName: null,
    items: [],
    blockedBy: null,
  } as never);
  vi.spyOn(db, 'getDoc').mockResolvedValue({
    name: 'POS-OPE-2026-00031',
    balance_details: openingBalances,
  } as never);
  vi.spyOn(call, 'get').mockImplementation((method: string) => {
    if (method === 'ury.ury_pos.till_controls.get_till_close_preview') {
      return Promise.resolve({
        message: {
          pos_profile: 'Main Restaurant POS',
          pos_opening_entry: 'POS-OPE-2026-00031',
          opening_user: 'cashier@example.com',
          blind_close: serverBlind,
          over_short_tolerance: 0,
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
    return Promise.resolve({ message: {} });
  });

  // Verify shouldMaskAmounts behaves as expected for roleMasked
  expect(shouldMaskAmounts(useRootStore.getState().user, usePOSStore.getState().posProfile)).toBe(
    Boolean(opts.roleMasked),
  );

  return { createSpy, submitSpy };
}

beforeEach(async () => {
  await initI18n('en');
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  useRootStore.setState(rootInit, true);
  usePOSStore.setState(posInit, true);
});

describe('frontend POSClosingDialog — PR-4 parity (Tie-Out, Return-AR, On-Account Unblock & Preflight)', () => {
  it('renders On Account KPI and Tankhill Settlement Tie-Out Strip (64,000 + 96,000 = 160,000 Balanced + 2 zero-value checks)', async () => {
    setupFrontendScenario({ invoices: TANKHILL_INVOICES });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const strip = await screen.findByTestId('pos-closing-tieout-strip');
    expect(strip).toBeVisible();
    expect(screen.getByTestId('pos-closing-tieout-tenders')).toHaveTextContent(/64,000/);
    expect(screen.getByTestId('pos-closing-tieout-on-account')).toHaveTextContent(/96,000/);
    expect(screen.getByTestId('pos-closing-tieout-grand-total')).toHaveTextContent(/160,000/);
    expect(screen.getByTestId('pos-closing-tieout-status')).toHaveAttribute('data-balanced', 'true');
    expect(screen.getByTestId('pos-closing-tieout-zero-value')).toHaveTextContent(/2/);

    const onAccountVal = screen.getByText('On account').nextElementSibling;
    expect(onAccountVal).toHaveClass('text-lg', 'font-semibold');
    expect(onAccountVal).toHaveTextContent(/96,000/);
    expect(document.body.textContent || '').not.toMatch(VENDOR_RE);
  });

  it('nets Return of On-Account invoice AR to 0 and keeps tie-out balanced', async () => {
    setupFrontendScenario({
      invoices: [
        TANKHILL_INVOICES[2],
        TANKHILL_INVOICES[3],
        {
          name: 'THI00273-RET',
          grand_total: -96000,
          rounded_total: -96000,
          net_total: -81356,
          total_qty: -3,
          paid_amount: 0,
          outstanding_amount: 0,
          change_amount: 0,
          account_for_change_amount: 'Cash - TH',
          is_return: 1,
          taxes: [],
          payments: [],
        },
      ],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    await screen.findByTestId('pos-closing-tieout-strip');
    const onAccountVal = screen.getByText('On account').nextElementSibling;
    expect(onAccountVal).toHaveTextContent(/0/);
    expect(onAccountVal).not.toHaveTextContent(/96,000/);
    expect(screen.getByTestId('pos-closing-tieout-return-ar')).toHaveTextContent(/96,000/);
    expect(screen.getByTestId('pos-closing-tieout-status')).toHaveAttribute('data-balanced', 'true');
  });

  it('unblocks 100% On-Account shift close with zero tender rows and submits cleanly', async () => {
    const { createSpy, submitSpy } = setupFrontendScenario({
      invoices: [TANKHILL_INVOICES[3]],
      openingBalances: [],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const notice = await screen.findByTestId('pos-closing-non-tender-notice');
    expect(notice).toBeVisible();
    expect(screen.queryByText(/No invoices were found/i)).toBeNull();

    const submitBtn = screen.getByRole('button', { name: /^Close POS$/i });
    expect(submitBtn).toBeEnabled();
    fireEvent.click(submitBtn);

    await waitFor(() => expect(createSpy).toHaveBeenCalledOnce());
    expect(createSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        payment_reconciliation: [],
        grand_total: 96000,
      }),
    );
    await waitFor(() => expect(submitSpy).toHaveBeenCalledWith('POS-CLO-2026-00031'));
  });

  it.each([
    { label: 'blind profile', blind: true, serverBlind: true, roleMasked: false },
    { label: 'server blind preview', blind: false, serverBlind: true, roleMasked: false },
    { label: 'role_masked_for_amounts', blind: false, serverBlind: false, roleMasked: true },
  ])('strictly hides the Settlement Tie-Out Strip and monetary figures under $label', async ({ blind, serverBlind, roleMasked }) => {
    setupFrontendScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 10000 }],
      blind,
      serverBlind,
      roleMasked,
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    await screen.findByText('Cash');
    expect(screen.queryByTestId('pos-closing-tieout-strip')).toBeNull();
    const text = document.body.textContent || '';
    expect(text).not.toMatch(/64,000|96,000|160,000|64000|96000|160000/);
    expect(text).not.toMatch(/Balanced|zero-value|complimentary/i);
  });

  it('renders consolidation_issues error blockers in MessageStrip and disables Close POS, while warnings remain non-blocking', async () => {
    setupFrontendScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 10000 }],
      consolidationIssues: [
        {
          code: 'POS-CLOSE-PERIOD-LOCKED',
          severity: 'error',
          message: '[POS-CLOSE-PERIOD-LOCKED] Accounting Period FY2026 is closed.',
          remediation: 'Ask finance to reopen the period before closing.',
        },
        {
          code: 'POS-CLOSE-MOP-ACCOUNT',
          severity: 'warning',
          message: '[POS-CLOSE-MOP-ACCOUNT] Unused mode lacks a default account.',
          remediation: 'Configure a company default account.',
        },
      ],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const blocker = await screen.findByTestId('pos-closing-consolidation-issue-POS-CLOSE-PERIOD-LOCKED');
    expect(blocker).toHaveAttribute('data-severity', 'error');
    expect(blocker).toHaveAttribute('role', 'alert');
    expect(blocker).toHaveTextContent('[POS-CLOSE-PERIOD-LOCKED]');
    expect(blocker).toHaveTextContent(/reopen the period/i);

    const warning = screen.getByTestId('pos-closing-consolidation-issue-POS-CLOSE-MOP-ACCOUNT');
    expect(warning).toHaveAttribute('data-severity', 'warning');
    expect(warning).toHaveAttribute('role', 'status');

    expect(screen.getByRole('button', { name: /^Close POS$/i })).toBeDisabled();
  });

  it('keeps Close POS enabled when consolidation_issues contains only warning advisories', async () => {
    setupFrontendScenario({
      invoices: TANKHILL_INVOICES,
      openingBalances: [{ mode_of_payment: 'Cash', opening_amount: 10000 }],
      consolidationIssues: [
        {
          code: 'POS-CLOSE-MOP-ACCOUNT',
          severity: 'warning',
          message: '[POS-CLOSE-MOP-ACCOUNT] Unused mode lacks a default account.',
          remediation: 'Configure a company default account.',
        },
      ],
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const warning = await screen.findByTestId('pos-closing-consolidation-issue-POS-CLOSE-MOP-ACCOUNT');
    expect(warning).toHaveAttribute('data-severity', 'warning');
    expect(screen.getByRole('button', { name: /^Close POS$/i })).toBeEnabled();
  });

  it('renders Settlement Tie-Out Strip cleanly in Arabic (RTL) in frontend with zero English fallback keys', async () => {
    await initI18n('ar');
    setupFrontendScenario({ invoices: TANKHILL_INVOICES });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    const strip = await screen.findByTestId('pos-closing-tieout-strip');
    expect(strip.textContent).not.toContain('pos_closing.');
    expect(strip.textContent).not.toMatch(/\bBalanced\b|\bTendered\b|\bTotal Sales\b/);
    const arSection = ((ar as Record<string, unknown>).pos_closing ?? {}) as Record<string, string>;
    expect(strip).toHaveTextContent(arSection.tieout_balanced);
  });

  it('renders coded [POS-CLOSE-*] submit errors in MessageStrip without stripping the code or leaking HTML', async () => {
    setupFrontendScenario({
      invoices: [TANKHILL_INVOICES[3]],
      submitError: {
        _server_messages: JSON.stringify([
          JSON.stringify({
            message:
              '<b>[POS-CLOSE-CREDIT-LIMIT]</b> Customer credit limit blocked consolidation.<script>alert(1)</script>',
          }),
        ]),
      },
    });

    render(<POSClosingDialog open onOpenChange={vi.fn()} />);

    await screen.findByTestId('pos-closing-non-tender-notice');
    fireEvent.click(screen.getByRole('button', { name: /^Close POS$/i }));

    const errorStrip = await screen.findByTestId('pos-closing-submit-error');
    expect(errorStrip).toHaveAttribute('role', 'alert');
    expect(within(errorStrip).getByTestId('pos-closing-error-code')).toHaveTextContent(
      '[POS-CLOSE-CREDIT-LIMIT]',
    );
    expect(errorStrip).toHaveTextContent(/Customer credit limit blocked consolidation/i);
    expect(errorStrip.innerHTML).not.toContain('<script');
    expect(errorStrip.textContent).not.toContain('<b>');
  });

  it.each([
    ['en', en],
    ['fr', fr],
    ['es', es],
    ['ar', ar],
  ] as const)('ships all PR-4 pos_closing keys across all 4 locales in frontend (%s) with zero vendor names', (_lang, catalog) => {
    const placeholders = (s: string) => (s.match(/\{\{\w+\}\}/g) ?? []).sort().join(',');
    const enSection = ((en as Record<string, unknown>).pos_closing ?? {}) as Record<string, string>;
    const section = ((catalog as Record<string, unknown>).pos_closing ?? {}) as Record<string, string>;

    for (const key of PR4_FRONTEND_LOCALE_KEYS) {
      expect(section[key]?.trim(), `frontend pos_closing.${key}`).toBeTruthy();
      expect(placeholders(section[key]), `placeholders for frontend pos_closing.${key}`).toBe(
        placeholders(enSection[key] ?? ''),
      );
      expect(section[key], `white-label check for frontend pos_closing.${key}`).not.toMatch(VENDOR_RE);
    }
  });
});
