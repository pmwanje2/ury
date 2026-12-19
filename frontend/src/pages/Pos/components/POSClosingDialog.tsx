import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  cn,
  messageToPlainText,
} from '@ury/ui';
import { Button } from '@ury/ui';
import { Spinner } from '@ury/ui';
import { db, formatCurrency, shouldMaskAmounts } from '@ury/core';
import { t } from '../i18n';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import ClosingPaymentTable from './ClosingPaymentTable';
import ChecklistGateDialog from './ChecklistGateDialog';
import MessageStrip from './MessageStrip';
import { getChecklist } from '../../../lib/pos/checklist-api';
import {
  getOpenPosOpeningEntries,
  getSubCashierPosInvoices,
  getMainCashierPosInvoices,
  createSubPosClosing,
  submitSubPosClosing,
  createPosClosingEntry,
  submitPosClosingEntry,
  type OpenPosOpeningEntry,
  type ClosingPaymentSummary,
} from '../lib/pos-closing-api';
import { getTillClosePreview, type TillClosePreview } from '../lib/till-controls-api';
import {
  aggregateClosingInvoices,
  computeTieOutSummary,
  EMPTY_TIEOUT_TOTALS,
  formatConsolidationIssue,
  parseCodedCloseError,
  type SettlementTieOutTotals,
} from '../lib/pos-closing-tieout';

interface POSClosingDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /**
   * Extension point for the CLOSING checklist gate (task E3). Called after
   * the cashier clears the Closing checklist (post successful POS close
   * submission), right before the dialog itself closes.
   */
  onClosingSubmitted?: () => void | Promise<void>;
}

interface OpeningBalanceDetail {
  mode_of_payment: string;
  opening_amount: number;
}

interface OpeningEntryDoc {
  name: string;
  balance_details?: OpeningBalanceDetail[];
}

const pad = (value: number) => String(value).padStart(2, '0');

/** Formats a Date as 'YYYY-MM-DD HH:mm:ss', matching the backend's expected format. */
function formatDateTime(date: Date): string {
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  );
}

function formatDate(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function formatTime(date: Date): string {
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/** Generic frappe-js-sdk fallbacks that carry no actionable detail. */
const GENERIC_ERROR_MESSAGES = new Set([
  'there was an error while updating the document.',
  'there was an error while creating the document.',
  'request failed with status code 500',
  'there was an error.',
  'internal server error',
]);

function readErrorProp(source: unknown, key: string): unknown {
  if (source && typeof source === 'object' && key in source) {
    return (source as Record<string, unknown>)[key];
  }
  return undefined;
}

/** Returns the substring after the first colon, or null when there is none. */
function detailAfterColon(text: string): string | null {
  const idx = text.indexOf(':');
  if (idx === -1) return null;
  return text.slice(idx + 1).trim() || null;
}

function combineWithFallback(fallback: string, detail: string): string {
  if (fallback && !detail.includes(fallback)) return `${fallback}: ${detail}`;
  return detail;
}

/**
 * Extracts a human-readable message from a Frappe API error. Frappe answers
 * errors in several shapes depending on where the exception was raised:
 * `_server_messages` (frappe.throw), `exception` / `exc` (uncaught exceptions
 * such as NegativeStockError, returned on HTTP 500 without _server_messages),
 * or a plain `message`. Each shape is checked on the error object directly
 * and on its axios `response.data` envelope. When a specific detail is found
 * it is prefixed with the fallback (e.g. "Failed to close POS: ..."), unless
 * the detail already contains it.
 */
function extractServerErrorMessage(error: unknown, fallback: string): string {
  const response = readErrorProp(error, 'response');
  const responseData =
    response && typeof response === 'object' ? readErrorProp(response, 'data') : undefined;
  const sources = [error, responseData];

  // a. _server_messages: JSON array of JSON-encoded { message: ... } entries.
  for (const source of sources) {
    const raw = readErrorProp(source, '_server_messages');
    if (typeof raw !== 'string') continue;
    try {
      const messages = JSON.parse(raw);
      const first = JSON.parse(messages[0]);
      if (first?.message) {
        return combineWithFallback(fallback, messageToPlainText(first.message as string));
      }
    } catch {
      // fall through to other extraction strategies
    }
  }

  // b. exception: "module.ClassName: human readable detail".
  for (const source of sources) {
    const raw = readErrorProp(source, 'exception');
    if (typeof raw !== 'string' || !raw.trim()) continue;
    const detail = detailAfterColon(raw);
    if (detail) return combineWithFallback(fallback, messageToPlainText(detail));
  }

  // c. exc: JSON array or newline-separated traceback; use its last line.
  for (const source of sources) {
    const raw = readErrorProp(source, 'exc');
    if (typeof raw !== 'string' || !raw.trim()) continue;
    let lastLine = raw;
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length > 0) {
        lastLine = String(parsed[parsed.length - 1]);
      }
    } catch {
      const lines = raw.trim().split('\n');
      lastLine = lines[lines.length - 1];
    }
    const detail = detailAfterColon(lastLine);
    if (detail) return combineWithFallback(fallback, messageToPlainText(detail));
  }

  // d. message: usable only when it isn't a generic SDK fallback string.
  for (const source of sources) {
    const raw = readErrorProp(source, 'message');
    if (typeof raw !== 'string' || !raw.trim()) continue;
    if (GENERIC_ERROR_MESSAGES.has(raw.trim().toLowerCase())) continue;
    return combineWithFallback(fallback, messageToPlainText(raw));
  }

  return fallback;
}

function buildRows(
  openingBalances: OpeningBalanceDetail[],
  expectedByMode: Record<string, number>,
  blindCashCount = false,
): ClosingPaymentSummary[] {
  const rows = new Map<string, ClosingPaymentSummary>();

  openingBalances.forEach((detail) => {
    const opening = Number(detail.opening_amount) || 0;
    rows.set(detail.mode_of_payment, {
      mode_of_payment: detail.mode_of_payment,
      opening_amount: opening,
      // Matches ERPNext Desk / Sub POS Closing: expected_amount =
      // opening_amount + sales_amount.
      expected_amount: opening,
      closing_amount: 0,
      difference: 0,
    });
  });

  Object.entries(expectedByMode).forEach(([mode, sales]) => {
    const existing = rows.get(mode);
    if (existing) {
      existing.expected_amount += sales;
    } else if (!blindCashCount) {
      rows.set(mode, {
        mode_of_payment: mode,
        opening_amount: 0,
        expected_amount: sales,
        closing_amount: 0,
        difference: 0,
      });
    }
  });

  return Array.from(rows.values());
}

const MASKED = '—';

const POSClosingDialog = ({ open, onOpenChange, onClosingSubmitted }: POSClosingDialogProps) => {
  const { posProfile, currency } = usePOSStore();
  const { user } = useRootStore();
  const tillCurrency = posProfile?.currency || currency;
  // Roles configured on the POS Profile do not see totals/expected amounts (display only).
  const maskAmounts = shouldMaskAmounts(user, posProfile);

  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [openingEntry, setOpeningEntry] = useState<OpenPosOpeningEntry | null>(null);
  const [closePreview, setClosePreview] = useState<TillClosePreview | null>(null);
  const [isSubCashier, setIsSubCashier] = useState(false);
  const [periodEndDate, setPeriodEndDate] = useState<Date>(new Date());
  const [invoiceCount, setInvoiceCount] = useState(0);
  const [totals, setTotals] = useState<SettlementTieOutTotals>(EMPTY_TIEOUT_TOTALS);
  const [rows, setRows] = useState<ClosingPaymentSummary[]>([]);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  // Set once the close submission (Sub POS Closing / POS Closing Entry) has
  // succeeded. Per plan decision D8, the Closing checklist gate hangs off
  // this success -- not off validatePOSClose() -- so it renders in place of
  // the closing form until the cashier clears it.
  const [showClosingChecklist, setShowClosingChecklist] = useState(false);
  // True when the Closing checklist gate fired BEFORE the close submission:
  // completing the checklist must resume the submission (the grillax
  // validations reject closing doc creation while role-based goals are
  // pending, so the checklist is a hard precondition in this mode).
  const [preCloseGate, setPreCloseGate] = useState(false);

  const blindCashCount = posProfile?.custom_blind_cash_count === 1 || closePreview?.blind_close === true;

  const loadClosingDetails = useCallback(async () => {
    if (!posProfile || !user) return;

    setIsLoading(true);
    setLoadError(null);
    setSubmitError(null);

    try {
      const openEntries = await getOpenPosOpeningEntries(posProfile.name);
      const ownEntry = openEntries.find((entry) => entry.user === user.name) ?? null;

      if (!ownEntry) {
        setOpeningEntry(null);
        setClosePreview(null);
        setLoadError(t('pos_closing.no_open_entry'));
        return;
      }
      setOpeningEntry(ownEntry);

      // Multi-cashier mode + current user is not the POS Profile's main
      // cashier (custom_main_cashier on applicable_for_users, surfaced here
      // as posProfile.owner) => this session closes via Sub POS Closing.
      const subCashier = posProfile.multiple_cashier === 1 && posProfile.owner !== user.name;
      setIsSubCashier(subCashier);

      const now = new Date();
      setPeriodEndDate(now);
      const end = formatDateTime(now);

      const [invoiceResult, entryPreview] = await Promise.all([
        subCashier
          ? getSubCashierPosInvoices(ownEntry.period_start_date, end, posProfile.name, user.name)
          : getMainCashierPosInvoices(ownEntry.period_start_date, end, posProfile.name, user.name),
        subCashier
          ? Promise.resolve(null)
          : getTillClosePreview(posProfile.name, ownEntry.name),
      ]);

      const preview = subCashier ? null : entryPreview;
      setClosePreview(preview);
      const isBlind = posProfile.custom_blind_cash_count === 1 || preview?.blind_close === true;
      const openingBalances =
        isBlind && preview?.payment_rows
          ? preview.payment_rows
          : (await db.getDoc<OpeningEntryDoc>('POS Opening Entry', ownEntry.name))?.balance_details ?? [];

      const invoices = Array.isArray(invoiceResult) ? invoiceResult : (invoiceResult?.invoices || []);
      const payments = Array.isArray(invoiceResult) ? undefined : invoiceResult?.payments;
      setInvoiceCount(invoices.length);
      const { totals: aggregatedTotals, expectedByMode } = aggregateClosingInvoices(invoices, payments);
      setTotals(aggregatedTotals);
      setRows(buildRows(openingBalances, expectedByMode, isBlind));
    } catch (error) {
      console.error('Failed to load POS closing details:', error);
      setLoadError(extractServerErrorMessage(error, t('pos_closing.load_failed')));
    } finally {
      setIsLoading(false);
    }
  }, [posProfile, user]);

  useEffect(() => {
    if (!open) return;
    setSubmitError(null);
    loadClosingDetails();
  }, [open, loadClosingDetails]);

  const handleRowChange = (modeOfPayment: string, closingAmount: number) => {
    setRows((prev) =>
      prev.map((row) =>
        row.mode_of_payment === modeOfPayment ? { ...row, closing_amount: closingAmount } : row
      )
    );
  };

  const handleOpenChange = (next: boolean) => {
    if (isSubmitting) return;
    if (!next) {
      setPreCloseGate(false);
    }
    onOpenChange(next);
  };

  const consolidationIssues = useMemo(
    () =>
      (closePreview?.consolidation_issues ?? []).map((issue) =>
        formatConsolidationIssue(issue, messageToPlainText),
      ),
    [closePreview?.consolidation_issues],
  );
  const hasConsolidationBlocker = consolidationIssues.some((issue) => issue.severity === 'error');
  const tieOut = useMemo(() => computeTieOutSummary(totals, tillCurrency), [totals, tillCurrency]);
  const parsedSubmitError = useMemo(
    () =>
      submitError
        ? parseCodedCloseError(messageToPlainText(submitError), t('pos_closing.submit_failed'))
        : null,
    [submitError],
  );

  const hasRows = useMemo(() => rows.length > 0, [rows]);
  const hasActivity = hasRows || invoiceCount > 0;
  const closeUnavailable =
    isSubmitting || isLoading || !!loadError || !openingEntry || !hasActivity || hasConsolidationBlocker;

  const handleSubmit = async () => {
    if (!openingEntry || !posProfile || !user || closeUnavailable) return;

    // Gate on the Closing checklist BEFORE creating the closing doc: the
    // role-based Dependent Checklist validations (grillax port) throw on
    // POS Closing Entry creation while pending goals have no Quality
    // Review, so collecting the checklist first is the only UI path that
    // lets the cashier actually clear the block.
    if (posProfile.name) {
      try {
        const { logStatus } = await getChecklist(posProfile.name, 'Closing');
        if (logStatus !== 'Complete') {
          setPreCloseGate(true);
          setShowClosingChecklist(true);
          return;
        }
      } catch (error) {
        console.error('Failed to check closing checklist status:', error);
        setPreCloseGate(true);
        setShowClosingChecklist(true);
        return;
      }
    }

    setIsSubmitting(true);
    setSubmitError(null);

    const paymentReconciliation = rows.map((row) => ({
      mode_of_payment: row.mode_of_payment,
      opening_amount: row.opening_amount,
      expected_amount: row.expected_amount,
      closing_amount: row.closing_amount,
      difference: row.closing_amount - row.expected_amount,
    }));

    try {
      if (isSubCashier) {
        const doc = await createSubPosClosing({
          pos_profile: posProfile.name,
          pos_opening_entry: openingEntry.name,
          user: user.name,
          period_start_date: openingEntry.period_start_date,
          period_end_date: formatDateTime(periodEndDate),
          payment_reconciliation: paymentReconciliation,
          grand_total: totals.grandTotal,
          net_total: totals.netTotal,
          total_quantity: totals.totalQty,
        });
        await submitSubPosClosing(doc.name);
      } else {
        const doc = await createPosClosingEntry({
          pos_profile: posProfile.name,
          pos_opening_entry: openingEntry.name,
          user: user.name,
          company: posProfile.company,
          period_start_date: openingEntry.period_start_date,
          period_end_date: formatDateTime(periodEndDate),
          posting_date: formatDate(periodEndDate),
          posting_time: formatTime(periodEndDate),
          payment_reconciliation: paymentReconciliation,
          grand_total: totals.grandTotal,
          net_total: totals.netTotal,
          total_quantity: totals.totalQty,
        });
        await submitPosClosingEntry(doc.name);
      }

      // Close submission succeeded -- gate on the Closing checklist before
      // notifying the parent and dismissing the dialog.
      if (posProfile?.name) {
        setShowClosingChecklist(true);
      } else {
        await onClosingSubmitted?.();
        onOpenChange(false);
      }
    } catch (error) {
      console.error('Failed to submit POS closing:', error);
      setSubmitError(extractServerErrorMessage(error, t('pos_closing.submit_failed')));
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleClosingChecklistComplete = async () => {
    setShowClosingChecklist(false);
    await onClosingSubmitted?.();
    onOpenChange(false);
  };

  // Pre-close gate: the close submission hasn't fired yet, so finishing the
  // checklist resumes it instead of dismissing the dialog.
  const handlePreCloseChecklistComplete = () => {
    setShowClosingChecklist(false);
    setPreCloseGate(false);
    void handleSubmit();
  };

  if (showClosingChecklist && posProfile?.name) {
    return (
      <ChecklistGateDialog
        posProfile={posProfile.name}
        checklistType="Closing"
        onComplete={preCloseGate ? handlePreCloseChecklistComplete : handleClosingChecklistComplete}
      />
    );
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        variant="xlarge"
        size="4xl"
        onClose={() => handleOpenChange(false)}
        className="max-h-[90vh] overflow-y-auto"
      >
        <DialogHeader>
          <DialogTitle>{t('pos_closing.title')}</DialogTitle>
          <DialogDescription>{t('pos_closing.description')}</DialogDescription>
        </DialogHeader>

        <div className="px-6 pb-4">
          {isLoading ? (
            <div className="flex items-center justify-center py-12">
              <Spinner message={t('pos_closing.loading')} />
            </div>
          ) : loadError ? (
            <p className="py-8 text-center text-sm text-destructive">{loadError}</p>
          ) : (
            <>
              {!blindCashCount && (
                <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
                  <div className="rounded-lg border border-border p-3">
                    <p className="text-xs text-text-tertiary">{t('pos_closing.on_account')}</p>
                    <p className="text-lg font-semibold text-foreground">
                      {maskAmounts ? MASKED : formatCurrency(totals.onAccount, tillCurrency)}
                    </p>
                  </div>
                  <div className="rounded-lg border border-border p-3">
                    <p className="text-xs text-text-tertiary">{t('pos_closing.grand_total')}</p>
                    <p className="text-lg font-semibold text-foreground">
                      {maskAmounts ? MASKED : formatCurrency(totals.grandTotal, tillCurrency)}
                    </p>
                  </div>
                  <div className="rounded-lg border border-border p-3">
                    <p className="text-xs text-text-tertiary">{t('pos_closing.net_total')}</p>
                    <p className="text-lg font-semibold text-foreground">
                      {maskAmounts ? MASKED : formatCurrency(totals.netTotal, tillCurrency)}
                    </p>
                  </div>
                  <div className="rounded-lg border border-border p-3">
                    <p className="text-xs text-text-tertiary">{t('pos_closing.total_qty')}</p>
                    <p className="text-lg font-semibold text-foreground">{totals.totalQty}</p>
                  </div>
                  <div className="rounded-lg border border-border p-3">
                    <p className="text-xs text-text-tertiary">{t('pos_closing.total_invoices')}</p>
                    <p className="text-lg font-semibold text-foreground">{invoiceCount}</p>
                  </div>
                </div>
              )}

              {!blindCashCount && !maskAmounts && invoiceCount > 0 && (
                <section
                  data-testid="pos-closing-tieout-strip"
                  aria-label={t('pos_closing.tieout_title')}
                  className="mb-4 rounded-lg border border-border bg-muted/40 px-3.5 py-2.5 text-sm"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold uppercase tracking-wide text-text-tertiary">
                      {t('pos_closing.tieout_title')}
                    </span>
                    <span
                      data-testid="pos-closing-tieout-status"
                      data-balanced={tieOut.isBalanced ? 'true' : 'false'}
                      className={cn(
                        'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-semibold',
                        tieOut.isBalanced
                          ? 'border-green-200 bg-green-100 text-green-800'
                          : 'border-amber-300 bg-amber-100 text-amber-900',
                      )}
                    >
                      {tieOut.isBalanced
                        ? t('pos_closing.tieout_balanced')
                        : t('pos_closing.tieout_unbalanced', {
                            delta: formatCurrency(tieOut.delta, tillCurrency),
                          })}
                    </span>
                  </div>
                  <div
                    data-testid="pos-closing-tieout-equation"
                    className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm tabular-nums text-foreground"
                  >
                    <span data-testid="pos-closing-tieout-tenders" className="font-medium">
                      {t('pos_closing.tieout_tenders_value', {
                        amount: formatCurrency(tieOut.expectedTenders, tillCurrency),
                      })}
                    </span>
                    <span aria-hidden="true" className="text-text-tertiary">+</span>
                    <span data-testid="pos-closing-tieout-on-account" className="font-medium">
                      {t('pos_closing.tieout_on_account_value', {
                        amount: formatCurrency(
                          tieOut.hasReturnArOffset ? tieOut.grossOnAccount : tieOut.onAccount,
                          tillCurrency,
                        ),
                      })}
                    </span>
                    {tieOut.hasReturnArOffset && (
                      <>
                        <span aria-hidden="true" className="text-text-tertiary">+</span>
                        <span data-testid="pos-closing-tieout-return-ar" className="font-medium">
                          {t('pos_closing.tieout_return_ar_value', {
                            amount: formatCurrency(tieOut.returnArOffset, tillCurrency),
                          })}
                        </span>
                      </>
                    )}
                    {tieOut.hasWriteOff && (
                      <>
                        <span aria-hidden="true" className="text-text-tertiary">+</span>
                        <span data-testid="pos-closing-tieout-write-off" className="font-medium">
                          {t('pos_closing.tieout_write_off_value', {
                            amount: formatCurrency(tieOut.writeOff, tillCurrency),
                          })}
                        </span>
                      </>
                    )}
                    <span aria-hidden="true" className="text-text-tertiary">=</span>
                    <span data-testid="pos-closing-tieout-grand-total" className="font-semibold">
                      {t('pos_closing.tieout_sales_value', {
                        amount: formatCurrency(tieOut.grandTotal, tillCurrency),
                      })}
                    </span>
                  </div>
                  {((totals.onAccountCount > 0 && tieOut.onAccount > 0) || totals.zeroValueCount > 0) && (
                    <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-text-tertiary">
                      {totals.onAccountCount > 0 && tieOut.onAccount > 0 && (
                        <span data-testid="pos-closing-tieout-on-account-hint">
                          {t('pos_closing.tieout_on_account_hint', { count: totals.onAccountCount })}
                        </span>
                      )}
                      {totals.zeroValueCount > 0 && (
                        <span
                          data-testid="pos-closing-tieout-zero-value"
                          className="inline-flex items-center rounded bg-muted px-1.5 py-0.5 font-medium text-foreground"
                        >
                          {t('pos_closing.tieout_zero_value_checks', { count: totals.zeroValueCount })}
                        </span>
                      )}
                    </div>
                  )}
                </section>
              )}

              {consolidationIssues.length > 0 && (
                <div
                  id="pos-closing-consolidation-issues"
                  data-testid="pos-closing-consolidation-issues"
                  className="mb-4 space-y-2"
                >
                  {consolidationIssues.map((issue, idx) => (
                    <MessageStrip
                      key={`${issue.code || 'issue'}-${idx}`}
                      testId={
                        issue.code
                          ? `pos-closing-consolidation-issue-${issue.code}`
                          : `pos-closing-consolidation-issue-${idx}`
                      }
                      severity={issue.severity}
                      role={issue.severity === 'error' ? 'alert' : 'status'}
                      title={
                        <span className="inline-flex flex-wrap items-center gap-1.5">
                          <span>
                            {t(
                              issue.severity === 'error'
                                ? 'pos_closing.preflight_blocker_title'
                                : 'pos_closing.preflight_warning_title',
                            )}
                          </span>
                          {issue.code && (
                            <code className="rounded bg-black/5 px-1.5 py-0.5 font-mono text-xs font-semibold">
                              [{issue.code}]
                            </code>
                          )}
                        </span>
                      }
                    >
                      <p className="mt-0.5 text-sm">{issue.message}</p>
                      {issue.remediation && (
                        <p className="mt-1 text-xs opacity-90">{issue.remediation}</p>
                      )}
                    </MessageStrip>
                  ))}
                  {hasConsolidationBlocker && (
                    <p className="text-xs font-medium text-destructive">
                      {t('pos_closing.preflight_blocked_hint')}
                    </p>
                  )}
                </div>
              )}

              {hasRows ? (
                <ClosingPaymentTable
                  rows={rows}
                  onChange={handleRowChange}
                  hideExpected={maskAmounts || blindCashCount}
                />
              ) : invoiceCount > 0 ? (
                <MessageStrip
                  testId="pos-closing-non-tender-notice"
                  severity="information"
                  role="status"
                >
                  {t(
                    blindCashCount || maskAmounts
                      ? 'pos_closing.no_tenders_blind_notice'
                      : 'pos_closing.no_tenders_on_account_notice',
                  )}
                </MessageStrip>
              ) : (
                <p className="py-8 text-center text-sm text-text-tertiary">
                  {t('pos_closing.no_invoices')}
                </p>
              )}
            </>
          )}
        </div>

        {parsedSubmitError && (
          <div className="px-6 pb-2">
            <MessageStrip
              testId="pos-closing-submit-error"
              role="alert"
              severity="error"
              title={
                parsedSubmitError.code ? (
                  <span className="inline-flex flex-wrap items-center gap-1.5">
                    <span>{t('pos_closing.submit_failed')}</span>
                    <code
                      data-testid="pos-closing-error-code"
                      className="rounded bg-red-100 px-1.5 py-0.5 font-mono text-xs font-semibold text-red-900"
                    >
                      [{parsedSubmitError.code}]
                    </code>
                  </span>
                ) : undefined
              }
            >
              {parsedSubmitError.code ? (
                <p className="mt-0.5 text-sm">{parsedSubmitError.detailText}</p>
              ) : (
                parsedSubmitError.plainText
              )}
            </MessageStrip>
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => handleOpenChange(false)} disabled={isSubmitting}>
            {t('common.cancel')}
          </Button>
          <Button
            onClick={handleSubmit}
            aria-describedby={hasConsolidationBlocker ? 'pos-closing-consolidation-issues' : undefined}
            disabled={closeUnavailable}
          >
            {isSubmitting ? t('pos_closing.submitting') : t('pos_closing.submit')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default POSClosingDialog;
