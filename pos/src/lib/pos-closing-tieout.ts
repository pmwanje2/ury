import type { POSClosingInvoice, POSClosingPayment } from './pos-closing-api';
import type { ConsolidationIssue } from './till-controls-api';

const ZERO_DECIMAL_CURRENCIES = new Set([
  'BIF', 'CLP', 'DJF', 'GNF', 'ISK', 'JPY', 'KMF', 'KRW', 'MGA', 'PYG', 'RWF', 'TZS', 'UGX', 'VND', 'VUV', 'XAF', 'XOF', 'XPF',
]);
const THREE_DECIMAL_CURRENCIES = new Set(['BHD', 'IQD', 'JOD', 'KWD', 'LYD', 'OMR', 'TND']);

export function currencyDecimalPlaces(code?: string | null): number {
  const norm = (code || '').trim().toUpperCase();
  if (!norm) return 2;
  if (ZERO_DECIMAL_CURRENCIES.has(norm)) return 0;
  if (THREE_DECIMAL_CURRENCIES.has(norm)) return 3;
  try {
    return new Intl.NumberFormat('en', { style: 'currency', currency: norm }).resolvedOptions()
      .maximumFractionDigits ?? 2;
  } catch {
    return 2;
  }
}

export function roundToCurrencyPrecision(amount: number, code?: string | null): number {
  const digits = currencyDecimalPlaces(code);
  const factor = Math.pow(10, digits);
  const rounded = Math.round((amount + Math.sign(amount) * 1e-12) * factor) / factor;
  return Object.is(rounded, -0) ? 0 : rounded;
}

export interface SettlementTieOutTotals {
  expectedTenders: number;
  grossOnAccount: number;
  returnArOffset: number;
  returnArCount: number;
  onAccount: number;
  onAccountCount: number;
  zeroValueCount: number;
  writeOff: number;
  grandTotal: number;
  netTotal: number;
  totalQty: number;
}

export const EMPTY_TIEOUT_TOTALS: SettlementTieOutTotals = {
  expectedTenders: 0,
  grossOnAccount: 0,
  returnArOffset: 0,
  returnArCount: 0,
  onAccount: 0,
  onAccountCount: 0,
  zeroValueCount: 0,
  writeOff: 0,
  grandTotal: 0,
  netTotal: 0,
  totalQty: 0,
};

/**
 * Computes the net Customer AR (on-account) impact of a single POS Invoice.
 * Native POS clamps return `outstanding_amount` to 0, so unrefunded returns
 * must offset AR via `Math.min(0, billTotal - paid - writeOff)` while cash-
 * refunded returns produce zero AR effect (matching `ury_pos/credit.py`).
 */
export function computeInvoiceArDelta(invoice: POSClosingInvoice): number {
  const grandTotal = Number(invoice.grand_total) || 0;
  const roundedTotal = Number(invoice.rounded_total) || 0;
  const billTotal = roundedTotal !== 0 ? roundedTotal : grandTotal;
  const isReturn = Boolean(Number(invoice.is_return));

  if (isReturn) {
    const writeOffAmt = Number(invoice.write_off_amount) || 0;
    const hasExplicitPaid = invoice.paid_amount !== undefined && invoice.paid_amount !== null;
    const paid = hasExplicitPaid
      ? Number(invoice.paid_amount) || 0
      : (invoice.payments || []).reduce((sum, payment) => sum + (Number(payment.amount) || 0), 0);
    return Math.min(0, billTotal - paid - writeOffAmt);
  }

  return Math.max(0, Number(invoice.outstanding_amount) || 0);
}

/**
 * Aggregates raw POS Invoice dicts into closing KPIs, settlement tie-out totals,
 * and per-mode expected sales tenders (net of change, excluding opening float
 * and till cash movements).
 */
export function aggregateClosingInvoices(
  invoices: POSClosingInvoice[],
  paymentsByMode?: POSClosingPayment[],
  paymentModes: string[] = [],
  paymentModeAccounts: Record<string, string | null> = {},
): {
  totals: SettlementTieOutTotals;
  expectedByMode: Record<string, number>;
  expectedForeignByMode: Record<string, number>;
  fxCurrencyByMode: Record<string, string>;
} {
  const totals: SettlementTieOutTotals = { ...EMPTY_TIEOUT_TOTALS };
  const expectedByMode: Record<string, number> = {};
  const expectedForeignByMode: Record<string, number> = {};
  const fxCurrencyByMode: Record<string, string> = {};

  invoices.forEach((invoice) => {
    const grandTotal = Number(invoice.grand_total) || 0;
    const roundedTotal = Number(invoice.rounded_total) || 0;
    const billTotal = roundedTotal !== 0 ? roundedTotal : grandTotal;
    const isReturn = Boolean(Number(invoice.is_return));
    const writeOffAmt = Number(invoice.write_off_amount) || 0;
    const roundingAdj = roundedTotal !== 0 ? grandTotal - roundedTotal : 0;

    const arDelta = computeInvoiceArDelta(invoice);
    totals.onAccount += arDelta;
    if (arDelta > 1e-9) {
      totals.grossOnAccount += arDelta;
      totals.onAccountCount += 1;
    } else if (arDelta < -1e-9) {
      totals.returnArOffset += arDelta;
      totals.returnArCount += 1;
    }

    if (!isReturn && Math.abs(grandTotal) <= 1e-6 && Math.abs(billTotal) <= 1e-6) {
      totals.zeroValueCount += 1;
    }

    totals.writeOff += writeOffAmt + roundingAdj;
    totals.grandTotal += grandTotal;
    totals.netTotal += Number(invoice.net_total) || 0;
    totals.totalQty += Number(invoice.total_qty) || 0;

    if (!paymentsByMode) {
      const payments = invoice.payments || [];
      const invChange = isReturn ? 0 : Number(invoice.change_amount) || 0;
      const rawPaymentTotal = payments.reduce((sum, payment) => sum + (Number(payment.amount) || 0), 0);
      totals.expectedTenders += rawPaymentTotal - invChange;

      const hasChangePayment = payments.some(
        (payment) => payment.account === invoice.account_for_change_amount,
      );
      if (invChange > 0 && !hasChangePayment) {
        const changeMode = paymentModes.find(
          (mode) => paymentModeAccounts[mode] === invoice.account_for_change_amount,
        );
        if (changeMode) {
          expectedByMode[changeMode] = (expectedByMode[changeMode] || 0) - invChange;
        }
      }
      payments.forEach((payment) => {
        let amount = Number(payment.amount) || 0;
        if (payment.account === invoice.account_for_change_amount) {
          amount -= invChange;
        }
        expectedByMode[payment.mode_of_payment] =
          (expectedByMode[payment.mode_of_payment] || 0) + amount;
        if (payment.custom_tender_currency) {
          fxCurrencyByMode[payment.mode_of_payment] = payment.custom_tender_currency;
          expectedForeignByMode[payment.mode_of_payment] =
            (expectedForeignByMode[payment.mode_of_payment] || 0) +
            (Number(payment.custom_tender_amount) || 0);
        }
      });
    } else {
      (invoice.payments || []).forEach((payment) => {
        if (payment.custom_tender_currency) {
          fxCurrencyByMode[payment.mode_of_payment] = payment.custom_tender_currency;
          expectedForeignByMode[payment.mode_of_payment] =
            (expectedForeignByMode[payment.mode_of_payment] || 0) +
            (Number(payment.custom_tender_amount) || 0);
        }
      });
    }
  });

  if (paymentsByMode) {
    paymentsByMode.forEach((payment) => {
      const amount = Number(payment.amount) || 0;
      totals.expectedTenders += amount;
      expectedByMode[payment.mode_of_payment] =
        (expectedByMode[payment.mode_of_payment] || 0) + amount;
      if (payment.custom_tender_currency) {
        fxCurrencyByMode[payment.mode_of_payment] = payment.custom_tender_currency;
        expectedForeignByMode[payment.mode_of_payment] =
          (expectedForeignByMode[payment.mode_of_payment] || 0) +
          (Number(payment.custom_tender_amount) || 0);
      }
    });
  }

  return { totals, expectedByMode, expectedForeignByMode, fxCurrencyByMode };
}

export interface TieOutSummary {
  expectedTenders: number;
  grossOnAccount: number;
  returnArOffset: number;
  onAccount: number;
  writeOff: number;
  grandTotal: number;
  reconciledTotal: number;
  delta: number;
  isBalanced: boolean;
  hasReturnArOffset: boolean;
  hasWriteOff: boolean;
}

export function computeTieOutSummary(
  totals: SettlementTieOutTotals,
  currency?: string | null,
): TieOutSummary {
  const digits = currencyDecimalPlaces(currency);
  const epsilon = 0.5 * Math.pow(10, -digits);
  const expectedTenders = roundToCurrencyPrecision(totals.expectedTenders, currency);
  const grossOnAccount = roundToCurrencyPrecision(totals.grossOnAccount, currency);
  const returnArOffset = roundToCurrencyPrecision(totals.returnArOffset, currency);
  const onAccount = roundToCurrencyPrecision(totals.onAccount, currency);
  const writeOff = roundToCurrencyPrecision(totals.writeOff, currency);
  const grandTotal = roundToCurrencyPrecision(totals.grandTotal, currency);
  const reconciledTotal = roundToCurrencyPrecision(expectedTenders + onAccount + writeOff, currency);
  const delta = roundToCurrencyPrecision(grandTotal - reconciledTotal, currency);

  return {
    expectedTenders,
    grossOnAccount,
    returnArOffset,
    onAccount,
    writeOff,
    grandTotal,
    reconciledTotal,
    delta,
    isBalanced: Math.abs(delta) <= epsilon,
    hasReturnArOffset: Math.abs(returnArOffset) > epsilon,
    hasWriteOff: Math.abs(writeOff) > epsilon,
  };
}

const CODED_CLOSE_ERROR_RE = /\[(POS-CLOSE-[A-Z0-9-]+)\]/;

export interface ParsedCodedCloseError {
  code: string | null;
  plainText: string;
  detailText: string;
}

export function parseCodedCloseError(
  plainText: string,
  fallbackPrefix?: string,
): ParsedCodedCloseError {
  const trimmed = plainText.trim();
  const match = CODED_CLOSE_ERROR_RE.exec(trimmed);
  if (!match) {
    return { code: null, plainText: trimmed, detailText: trimmed };
  }
  const code = match[1];
  let detail = trimmed.replace(CODED_CLOSE_ERROR_RE, '').replace(/\s+/g, ' ').trim();
  if (fallbackPrefix && detail.startsWith(`${fallbackPrefix}:`)) {
    detail = detail.slice(fallbackPrefix.length + 1).trim();
  } else if (detail.startsWith(':')) {
    detail = detail.slice(1).trim();
  }
  return { code, plainText: trimmed, detailText: detail || trimmed };
}

export interface FormattedConsolidationIssue {
  code: string;
  severity: 'error' | 'warning';
  message: string;
  remediation: string | null;
}

export function formatConsolidationIssue(
  issue: ConsolidationIssue,
  sanitize: (input: string) => string,
): FormattedConsolidationIssue {
  const cleanCode = sanitize(issue.code || '').replace(/^\[|\]$/g, '').trim();
  const rawMessage = sanitize(issue.message || '').trim();
  const escapedCode = cleanCode.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const strippedMessage = cleanCode
    ? rawMessage.replace(new RegExp(`^\\[${escapedCode}\\]\\s*`, 'i'), '').trim()
    : rawMessage;
  const cleanRemediation = issue.remediation ? sanitize(issue.remediation).trim() : '';
  const showRemediation = Boolean(
    cleanRemediation && !strippedMessage.toLowerCase().includes(cleanRemediation.toLowerCase()),
  );
  return {
    code: cleanCode,
    severity: issue.severity === 'error' ? 'error' : 'warning',
    message: strippedMessage || rawMessage,
    remediation: showRemediation ? cleanRemediation : null,
  };
}
