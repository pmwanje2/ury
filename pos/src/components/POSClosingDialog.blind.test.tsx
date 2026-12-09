// Ported from fork pos/tests/POSClosingDialog.test.tsx (T2: blind cash count,
// hidden sales-only tenders, server-mapped change account, zero counts).
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { call, db } from '@ury/core';
import { initI18n } from '../i18n';
import { getMainCashierPosInvoices, getOpenPosOpeningEntries } from '../lib/pos-closing-api';
import POSClosingDialog from './POSClosingDialog';

const state = vi.hoisted(() => ({
  profile: {
    name: 'POS-1', company: 'Test Co', multiple_cashier: 0,
    custom_blind_cash_count: 1 as number | undefined,
    payment_mode_accounts: { Cash: 'Cash - TC', Card: 'Card - TC' },
  },
  paymentModes: ['Cash'],
  user: { name: 'cashier@example.com' },
}));

vi.mock('../store/pos-store', () => ({
  usePOSStore: () => ({ posProfile: state.profile, paymentModes: state.paymentModes }),
}));
vi.mock('../store/root-store', () => ({ useRootStore: () => ({ user: state.user }) }));
vi.mock('../lib/pos-closing-api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../lib/pos-closing-api')>(),
  getOpenPosOpeningEntries: vi.fn(),
  getMainCashierPosInvoices: vi.fn(),
}));

let container: HTMLDivElement;
let root: Root;
// Frappe SDK doc typings require audit fields the dialog never reads.
type AnyDoc = never;
type Balance = { mode_of_payment: string; opening_amount: number };
let previewBalances: Balance[];
let serverBlind: boolean | undefined;
function setOpeningBalances(rows: Balance[]) {
  previewBalances = rows;
  vi.mocked(db.getDoc).mockResolvedValue({ name: 'POS-OPE-1', balance_details: rows } as AnyDoc);
}

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  await initI18n('en');
  state.profile.custom_blind_cash_count = 1;
  state.paymentModes = ['Cash'];
  vi.mocked(getOpenPosOpeningEntries).mockResolvedValue([{
    name: 'POS-OPE-1', pos_profile: 'POS-1', user: 'cashier@example.com',
    period_start_date: '2026-10-01 08:10:00',
  } as never]);
  vi.mocked(getMainCashierPosInvoices).mockResolvedValue([{
    name: 'POS-INV-1', grand_total: 654.32, net_total: 600.11, total_qty: 7,
    change_amount: 0, account_for_change_amount: 'Cash', taxes: [],
    payments: [{ mode_of_payment: 'Cash', amount: 654.32, account: 'Cash' }],
  } as never]);
  vi.spyOn(db, 'getDoc');
  setOpeningBalances([{ mode_of_payment: 'Cash', opening_amount: 10 }]);
  serverBlind = undefined;
  vi.spyOn(call, 'get').mockImplementation(async <T,>(method: string): Promise<T> => {
    if (method === 'ury.ury.api.ury_server_time.get_server_time') {
      return { message: '2026-10-01T10:12:13.123456' } as T;
    }
    if (method.endsWith('.get_till_close_preview')) {
      return { message: { pos_opening_entry: 'POS-OPE-1', blind_close: serverBlind ?? !!state.profile.custom_blind_cash_count,
        payment_rows: previewBalances, pending_movements: [], open_checks: [] } } as T;
    }
    if (method === 'ury.ury_pos.api.get_checklist') {
      return { message: { items: [], log_name: null, log_status: 'Complete' } } as T;
    }
    throw new Error(`Unexpected closing API call: ${method}`);
  });
  vi.spyOn(console, 'error').mockImplementation(() => {});
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function renderClosing(key?: string) {
  await act(async () => root.render(<POSClosingDialog key={key} open onOpenChange={() => {}} />));
  expect(container.querySelector('input[type="number"]')).not.toBeNull();
  return container.textContent || '';
}

async function setInput(input: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

const rowModes = () => Array.from(container.querySelectorAll('tbody tr'))
  .map((row) => row.querySelector('td')?.textContent);

async function renderPaymentModes(withCardSales: boolean) {
  vi.mocked(getMainCashierPosInvoices).mockResolvedValue([{
    name: 'POS-INV-1', grand_total: withCardSales ? 150 : 100,
    net_total: withCardSales ? 150 : 100, total_qty: 1,
    change_amount: 0, account_for_change_amount: 'Cash', taxes: [],
    payments: [
      { mode_of_payment: 'Cash', amount: 100, account: 'Cash' },
      ...(withCardSales ? [{ mode_of_payment: 'Card', amount: 50, account: 'Card' }] : []),
    ],
  } as never]);
  await renderClosing(String(withCardSales));
  return Array.from(container.querySelectorAll('tbody tr'));
}

describe('blind cash count payment modes', () => {
  it('lets the cashier count a removed opening tender without revealing its expected amount', async () => {
    state.paymentModes = ['Cash', 'Card'];
    setOpeningBalances([
      { mode_of_payment: 'Cash', opening_amount: 10 },
      { mode_of_payment: 'Card', opening_amount: 0 },
      { mode_of_payment: 'Vouchers', opening_amount: 40 },
    ]);
    await renderClosing();
    expect(rowModes()).toEqual(['Cash', 'Card', 'Vouchers']);
    const voucherRow = container.querySelector('tbody tr:last-child')!;
    expect(voucherRow.querySelector('td[data-label="Opening"]')?.textContent).toContain('40');
    const count = voucherRow.querySelector<HTMLInputElement>('input[type="number"]')!;
    await setInput(count, '42');
    expect(count.value).toBe('42');
    expect(container.querySelector('td[data-label="Expected"]')).toBeNull();
    expect(db.getDoc).not.toHaveBeenCalledWith('POS Opening Entry', 'POS-OPE-1');
  });

  it('uses the server blind preview without reading the raw opening resource', async () => {
    state.profile.custom_blind_cash_count = 0;
    state.paymentModes = [];
    serverBlind = true;
    previewBalances = [{ mode_of_payment: 'Preview Cash', opening_amount: 10 }];
    const text = await renderClosing();
    expect(db.getDoc).not.toHaveBeenCalledWith('POS Opening Entry', 'POS-OPE-1');
    expect(rowModes()).toEqual(['Preview Cash']);
    expect(text).not.toContain('Grand Total');
  });

  it.each([
    { profileModes: ['Cash', 'Card', 'Cash'], expectedModes: ['Cash', 'Card'] },
    { profileModes: [], expectedModes: ['Cash'] },
  ])('keeps rows independent of Card sales with cached modes $profileModes', async ({ profileModes, expectedModes }) => {
    state.paymentModes = profileModes;
    const rowsWithoutSales = await renderPaymentModes(false);
    const modesWithoutSales = rowsWithoutSales.map((row) => row.querySelector('td')?.textContent);
    const visibleRowsWithoutSales = rowsWithoutSales.map((row) => row.outerHTML);

    const rowsWithSales = await renderPaymentModes(true);
    const modesWithSales = rowsWithSales.map((row) => row.querySelector('td')?.textContent);
    const visibleRowsWithSales = rowsWithSales.map((row) => row.outerHTML);

    expect(modesWithSales).toEqual(modesWithoutSales);
    expect(modesWithoutSales).toEqual(expectedModes);
    expect(visibleRowsWithSales).toEqual(visibleRowsWithoutSales);
  });

  it.each([0, undefined])('keeps sales-derived rows when blind count is %s', async (flag) => {
    state.profile.custom_blind_cash_count = flag;
    state.paymentModes = ['Cash', 'Card'];

    const rowsWithoutSales = await renderPaymentModes(false);
    expect(rowsWithoutSales.map((row) => row.querySelector('td')?.textContent)).toEqual(['Cash']);

    const rowsWithSales = await renderPaymentModes(true);
    expect(rowsWithSales.map((row) => row.querySelector('td')?.textContent)).toEqual(['Cash', 'Card']);
    expect(rowsWithSales[1].querySelectorAll('td')[2].textContent).toBe('₹ 50');
  });
});

describe('blind cash count reconciliation', () => {
  it('submits sales-only tenders with a zero count without changing the rendered dialog', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    // The browser clock precedes opening; both blind-close payloads must still use server time.
    vi.setSystemTime(new Date('2026-10-01T06:31:00'));
    const postSpy = vi.spyOn(call, 'post').mockResolvedValue({
      message: { name: 'POS-CLO-1', docstatus: 1 },
    });

    const dialogMarkup = () => {
      // Remounting changes React's generated title ID, not the cashier-visible UI.
      const titleId = container.querySelector('[role="dialog"]')!.getAttribute('aria-labelledby')!;
      return container.innerHTML.split(titleId).join('closing-dialog-title');
    };
    const renderedDialogs: string[][] = [];

    for (const withCardSales of [false, true]) {
      const paymentRows = await renderPaymentModes(withCardSales);
      expect(paymentRows.map((row) => row.querySelector('td')?.textContent)).toEqual(['Cash']);
      const beforeCount = dialogMarkup();
      await setInput(paymentRows[0].querySelector<HTMLInputElement>('input[type="number"]')!, '100');
      const afterCount = dialogMarkup();
      expect(container.querySelectorAll('p.text-amber-700')).toHaveLength(0);

      const submit = Array.from(container.querySelectorAll('button'))
        .find((button) => button.textContent === 'Close POS')!;
      expect(submit.disabled).toBe(false);
      await act(async () => submit.click());
      renderedDialogs.push([beforeCount, afterCount, dialogMarkup()]);

      const confirm = Array.from(container.querySelectorAll('button'))
        .find((button) => button.textContent === 'Yes, Close POS')!;
      await act(async () => confirm.click());
    }

    expect(renderedDialogs[1]).toEqual(renderedDialogs[0]);
    expect(getMainCashierPosInvoices).toHaveBeenLastCalledWith(
      '2026-10-01 08:10:00', '2026-10-01 10:12:13', 'POS-1', 'cashier@example.com'
    );
    expect(postSpy).toHaveBeenCalledTimes(2);
    expect(postSpy.mock.calls[0]).toEqual([
      'ury.ury_pos.till_controls.close_till_with_controls',
      expect.objectContaining({
        pos_profile: 'POS-1',
        pos_opening_entry: 'POS-OPE-1',
        period_end_date: '2026-10-01 10:12:13',
        counted_payments: [{ mode_of_payment: 'Cash', closing_amount: 100 }],
      }),
    ]);
    expect(postSpy.mock.calls[1]).toEqual([
      'ury.ury_pos.till_controls.close_till_with_controls',
      expect.objectContaining({
        pos_profile: 'POS-1',
        pos_opening_entry: 'POS-OPE-1',
        period_end_date: '2026-10-01 10:12:13',
        counted_payments: [
          { mode_of_payment: 'Cash', closing_amount: 100 },
          { mode_of_payment: 'Card', closing_amount: 0 },
        ],
      }),
    ]);
  });
});

describe('non-blind expected cash display', () => {
  it('moves card-only invoice change to the mode mapped to the change account', async () => {
    state.profile.custom_blind_cash_count = 0;
    state.paymentModes = ['Cash', 'Card'];
    setOpeningBalances([
        { mode_of_payment: 'Cash', opening_amount: 100000 },
        { mode_of_payment: 'Card', opening_amount: 0 },
      ]);
    vi.mocked(getMainCashierPosInvoices).mockResolvedValue([
      {
        name: 'POS-INV-TIP', grand_total: 50000, net_total: 50000, total_qty: 1,
        change_amount: 5000, account_for_change_amount: 'Cash - TC', taxes: [],
        payments: [{ mode_of_payment: 'Card', amount: 55000, account: 'Card - TC' }],
      },
      {
        name: 'POS-INV-CARD', grand_total: 30000, net_total: 30000, total_qty: 1,
        change_amount: 0, account_for_change_amount: 'Cash - TC', taxes: [],
        payments: [{ mode_of_payment: 'Card', amount: 30000, account: 'Card - TC' }],
      },
    ] as never);

    await renderClosing('card-tip-display');

    const rows = Array.from(container.querySelectorAll('tbody tr'));
    const row = (mode: string) => rows.find(
      (candidate) => candidate.querySelector('td')?.textContent === mode,
    )!;
    expect(row('Cash').querySelectorAll('td')[2].textContent).toContain('95');
    expect(row('Card').querySelectorAll('td')[2].textContent).toContain('85');
  });
});

describe('blind cash count totals', () => {
  it('hides the Grand Total card and its expected amount before the cashier declares', async () => {
    const text = await renderClosing();
    expect(text).not.toContain('Grand Total');
    expect(text).not.toContain('654.32');
  });

  it('hides the Net Total card and its expected amount before the cashier declares', async () => {
    const text = await renderClosing();
    expect(text).not.toContain('Net Total');
    expect(text).not.toContain('600.11');
  });

  it('hides the Expected and Difference columns before the cashier declares', async () => {
    const text = await renderClosing();
    expect(text).not.toContain('Expected');
    expect(text).not.toContain('Difference');
    expect(container.querySelectorAll('thead th')).toHaveLength(3);
  });

  it.each([
    { label: 'Total Quantity', value: '7' },
    { label: 'Total Invoices', value: '1' },
  ])('hides the $label card and its sales activity before the cashier declares', async ({ label, value }) => {
    const text = await renderClosing();
    expect(text).not.toContain(label);
    const summaryValues = Array.from(container.querySelectorAll('p.text-lg.font-semibold'))
      .map((summary) => summary.textContent);
    expect(summaryValues).not.toContain(value);
  });

  it.each([0, undefined])('keeps totals and activity summaries visible when blind count is %s', async (flag) => {
    state.profile.custom_blind_cash_count = flag;
    const text = await renderClosing();
    expect(text).toContain('Grand Total');
    expect(text).toContain('654.32');
    expect(text).toContain('Net Total');
    expect(text).toContain('600.11');
    expect(text).toContain('Total Quantity');
    expect(text).toContain('Total Invoices');
    expect(text).toContain('Expected');
    const summaryValues = Array.from(container.querySelectorAll('p.text-lg.font-semibold'))
      .map((summary) => summary.textContent);
    expect(summaryValues).toContain('7');
    expect(summaryValues).toContain('1');
  });
});

async function countPayments(cardSales: number, cashOpening = 10, cashCount = 100, cardCount = 0) {
  setOpeningBalances([
      { mode_of_payment: 'Cash', opening_amount: cashOpening },
      { mode_of_payment: 'Card', opening_amount: 0 },
    ]);
  vi.mocked(getMainCashierPosInvoices).mockResolvedValue([{
    name: 'POS-INV-1', grand_total: 100 + cardSales, net_total: 100 + cardSales, total_qty: 1,
    change_amount: 0, account_for_change_amount: 'Cash', taxes: [],
    payments: [
      { mode_of_payment: 'Cash', amount: 100, account: 'Cash' },
      { mode_of_payment: 'Card', amount: cardSales, account: 'Card' },
    ],
  } as never]);
  await renderClosing(`${cardSales}:${cashOpening}:${cashCount}:${cardCount}`);

  for (const [mode, amount] of [['Cash', cashCount], ['Card', cardCount]] as const) {
    const row = Array.from(container.querySelectorAll('tbody tr'))
      .find((candidate) => candidate.querySelector('td')?.textContent === mode);
    const input = row?.querySelector<HTMLInputElement>('input[type="number"]');
    expect(input).toBeTruthy();
    await setInput(input!, String(amount));
  }

  const submit = Array.from(container.querySelectorAll('button'))
    .find((button) => button.textContent === 'Close POS');
  expect(submit?.disabled).toBe(false);
  return Array.from(container.querySelectorAll('p.text-amber-700'))
    .map((warning) => warning.textContent);
}

const ZERO_ROW_WARNING =
  'One or more payment modes were left at 0 despite having activity today. Double-check before submitting.';

describe('blind cash count zero-row warnings', () => {
  it('produces identical warnings for Card sales of 50 and 0 with the same opening and counted amounts', async () => {
    const warningsWithSales = await countPayments(50);
    const warningsWithoutSales = await countPayments(0);

    expect(warningsWithSales).toEqual(warningsWithoutSales);
    expect(warningsWithSales).toEqual([]);
  });

  it('still warns in blind mode when a nonzero opening amount is counted as zero', async () => {
    const warnings = await countPayments(50, 10, 0, 100);
    expect(warnings).toEqual([ZERO_ROW_WARNING]);
  });

  it.each([0, undefined])('keeps sales-based warnings when blind count is %s', async (flag) => {
    state.profile.custom_blind_cash_count = flag;
    const warningsWithSales = await countPayments(50);
    const warningsWithoutSales = await countPayments(0);

    expect(warningsWithSales).toEqual([ZERO_ROW_WARNING]);
    expect(warningsWithoutSales).toEqual([]);
  });
});

async function renderCountedClose({ blind, cashSales }: { blind: boolean; cashSales: number }) {
  state.profile.custom_blind_cash_count = blind ? 1 : 0;
  state.paymentModes = ['Cash', 'Card'];
  setOpeningBalances([
      { mode_of_payment: 'Cash', opening_amount: 0 },
      { mode_of_payment: 'Card', opening_amount: 0 },
    ]);
  vi.mocked(getMainCashierPosInvoices).mockResolvedValue(
    (cashSales === 0
      ? [
          {
            name: 'VOID-1', grand_total: 0, net_total: 0, total_qty: 0,
            change_amount: 0, account_for_change_amount: 'Cash', taxes: [], payments: [],
          },
        ]
      : [{
          name: 'POS-INV-CASH', grand_total: cashSales, net_total: cashSales, total_qty: 1,
          change_amount: 0, account_for_change_amount: 'Cash', taxes: [],
          payments: [{ mode_of_payment: 'Cash', amount: cashSales, account: 'Cash' }],
        }]) as never,
  );
  await renderClosing(`counted:${blind}:${cashSales}`);

  expect(rowModes()).toEqual(['Cash', 'Card']);
  for (const mode of ['Cash', 'Card']) {
    const row = Array.from(container.querySelectorAll('tbody tr'))
      .find((candidate) => candidate.querySelector('td')?.textContent === mode);
    await setInput(row!.querySelector<HTMLInputElement>('input[type="number"]')!, '0');
  }

  const submit = Array.from(container.querySelectorAll('button'))
    .find((button) => button.textContent === 'Close POS');
  expect(submit).toBeTruthy();
  return {
    submit: submit!,
    messages: Array.from(container.querySelectorAll('p.text-amber-700')).map((node) => node.textContent),
    text: container.textContent || '',
  };
}

describe('counted zero close', () => {
  it.each([
    { blind: false, label: 'visible counts' },
    { blind: true, label: 'blind count' },
  ])('enables Close POS when every mode is opening 0, expected 0, and counted 0 ($label)', async ({ blind }) => {
    const { submit, messages, text } = await renderCountedClose({ blind, cashSales: 0 });

    expect(messages).toEqual([]);
    expect(submit.disabled).toBe(false);
    if (blind) {
      expect(text).not.toContain('Expected');
      expect(text).not.toContain('Grand Total');
    }
  });

  it('a blind zero count reads the same with or without expected cash', async () => {
    const withExpectedCash = await renderCountedClose({ blind: true, cashSales: 40 });
    const withoutExpectedCash = await renderCountedClose({ blind: true, cashSales: 0 });

    expect(withExpectedCash.submit.disabled).toBe(false);
    expect(withExpectedCash.messages).toEqual([]);
    expect(withoutExpectedCash.messages).toEqual([]);
    expect(withExpectedCash.submit.disabled).toBe(withoutExpectedCash.submit.disabled);
    expect(withExpectedCash.text).toBe(withoutExpectedCash.text);
    expect(withExpectedCash.text).not.toContain('Expected');
    expect(withExpectedCash.text).not.toContain('₹ 40');
    expect(withExpectedCash.text).not.toContain(ZERO_ROW_WARNING);
  });
});
