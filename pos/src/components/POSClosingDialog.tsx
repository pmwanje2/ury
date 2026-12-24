import { AlertTriangle, ShieldAlert } from 'lucide-react';
import { cn } from '@ury/ui';
import MessageStrip from './MessageStrip';
import { validateClosing, CLOSE_OTHER_REASON_ID, OVER_SHORT_REASON_ID, tipCashInputId } from '../lib/pos-closing-validation';
import { revealField } from '../lib/reveal-field';
import ExistingClosingPanel from './ExistingClosingPanel';
import ShiftVoidSummary from './ShiftVoidSummary';
import { saveOpeningFloat, type OpeningFloat } from '../lib/next-opening-defaults';
import { revokeConfirmedOpening } from '../lib/confirmed-opening';
import TillLogout from './TillLogout';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  messageToPlainText,
} from '@ury/ui';
import { Button, Checkbox, Input, Select, SelectItem } from '@ury/ui';
import { showToast, Spinner } from '@ury/ui';
import { call, db, formatCurrency, shouldMaskAmounts } from '@ury/core';
import { t } from '../i18n';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import ClosingPaymentTable from './ClosingPaymentTable';
import { isBlindCashCount } from '../lib/pos-closing-visibility';
import ChecklistGateDialog from './ChecklistGateDialog';
import ManagerApproval, { type ManagerApprovalResult } from './ManagerApproval';
import { getChecklist } from '../lib/checklist-api';
import { type POSInvoice } from '../lib/invoice-api';
import { findOpenCheck } from '../lib/open-check';
import { isOpeningExpired, useShiftState } from '../lib/shift-state';
import { extractErrorMessage } from '../lib/table-api';
import { getShiftCashMovementTotals } from '../lib/till-cash-api';
import { currencyPrecisionFor } from '../lib/discount-api';
import {
  getShiftTipDeclarationRows,
  type ShiftTipDeclarationRow,
  type ShiftJobSummaryRow,
} from '../lib/tips-declaration-api';
import {
  closeTillWithControls,
  forceCloseTill,
  getTillCloseStatus,
  retryTillClose,
  reopenTill,
  type ExistingTillClosing,
  getTillClosePreview,
  listOpenTills,
  loadActivePosReasonForClaim,
  type OpenTillRow,
  type TillClosePreview,
  type TillCloseStatus,
} from '../lib/till-controls-api';
import {
  getOpenPosOpeningEntries,
  getSubCashierPosInvoices,
  getMainCashierPosInvoices,
  createSubPosClosing,
  submitSubPosClosing,
  createPosClosingEntry,
  submitPosClosingEntry,
  type ClosingPaymentSummary,
} from '../lib/pos-closing-api';
import {
  aggregateClosingInvoices,
  computeTieOutSummary,
  currencyDecimalPlaces,
  EMPTY_TIEOUT_TOTALS,
  formatConsolidationIssue,
  parseCodedCloseError,
  roundToCurrencyPrecision,
  type SettlementTieOutTotals,
} from '../lib/pos-closing-tieout';

export { currencyDecimalPlaces, roundToCurrencyPrecision };

type ClosingProfile = Pick<NonNullable<ReturnType<typeof usePOSStore.getState>['posProfile']>,
  'name' | 'company' | 'owner' | 'currency' | 'multiple_cashier' | 'custom_blind_cash_count' |
  'require_tip_declaration' | 'require_over_short_reason' | 'over_short_reason_tolerance' |
  'payment_mode_accounts' | 'payment_mode_meta' | 'over_short_tolerance'>;

interface TargetContext {
  profile: ClosingProfile;
  modes: import('../lib/payment-api').PaymentModeConfig[];
}

interface POSClosingDialogProps {
  resolveTarget?: boolean;
  targetContext?: TargetContext;
  mandatory?: boolean;
  requiredOpeningId?: string;
  onRequiredOpeningMissing?: () => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /**
   * Extension point for the CLOSING checklist gate (task E3). Called after
   * the cashier clears the Closing checklist (post successful POS close
   * submission), right before the dialog itself closes.
   */
  onClosingSubmitted?: () => void | Promise<void>;
  /** Opens one of the bills that hold the shift open. Leave out where the till cannot leave this screen. */
  onOpenCheck?: (check: POSInvoice) => void;
}

interface OpeningBalanceDetail {
  mode_of_payment: string;
  opening_amount: number;
}

interface OpeningEntryDoc {
  name: string;
  balance_details?: OpeningBalanceDetail[];
}

const MASKED = '—';
const NO_PAYMENT_MODES: string[] = [];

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

/**
 * Fetches the Frappe server's current time via the whitelisted
 * `ury.ury.api.ury_server_time.get_server_time` endpoint, so the closing
 * period's end boundary is anchored to the same clock as `period_start_date`
 * (set server-side by POS Opening Entry). Falls back to the browser's local
 * clock if the call fails, so closing isn't blocked by an unrelated network
 * hiccup.
 *
 * The server returns `now_datetime().isoformat()`, e.g.
 * "2026-09-08T10:15:23.123456" -- already in the site's system timezone, no
 * client-side tz conversion needed. Microseconds are dropped before parsing
 * (mirrors pos_closing_entry.js) since `Date` parsing of
 * fractional seconds beyond milliseconds is inconsistent across browsers.
 */
async function getServerNow(): Promise<Date> {
  try {
    const response = await call.get<{ message: string }>(
      'ury.ury.api.ury_server_time.get_server_time'
    );
    const [datePart, timePartWithMicros] = response.message.split('T');
    const timePart = (timePartWithMicros || '00:00:00').split('.')[0];
    const parsed = new Date(`${datePart}T${timePart}`);
    if (Number.isNaN(parsed.getTime())) {
      throw new Error(`Unparseable server time: ${response.message}`);
    }
    return parsed;
  } catch (error) {
    console.error('Failed to fetch server time, falling back to local clock:', error);
    return new Date();
  }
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

/**
 * Blind count seeds rows only from the opening and the profile's cached
 * payment modes, so which rows appear never reveals sales activity.
 * Sales-only modes are returned separately for reconciliation.
 */
function buildRows(
  openingBalances: OpeningBalanceDetail[],
  expectedByMode: Record<string, number>,
  blindCashCount = false,
  profilePaymentModes: string[] = [],
  expectedForeignByMode: Record<string, number> = {},
  fxCurrencyByMode: Record<string, string> = {},
  tillCurrency?: string,
): { visible: ClosingPaymentSummary[]; hidden: ClosingPaymentSummary[] } {
  const rows = new Map<string, ClosingPaymentSummary>();
  const hidden = new Map<string, ClosingPaymentSummary>();
  const rowBalances = blindCashCount
    ? [
        ...openingBalances,
        ...profilePaymentModes.map((mode) => ({ mode_of_payment: mode, opening_amount: 0 })),
      ]
    : openingBalances;

  const enrichFx = (row: ClosingPaymentSummary): ClosingPaymentSummary => {
    const curr = fxCurrencyByMode[row.mode_of_payment];
    if (!curr || curr === tillCurrency) return row;
    const expectedFx = expectedForeignByMode[row.mode_of_payment] || 0;
    const rate = expectedFx > 0 && row.expected_amount > 0 ? row.expected_amount / expectedFx : undefined;
    return {
      ...row,
      custom_tender_currency: curr,
      custom_expected_foreign_amount: expectedFx,
      custom_closing_foreign_amount: 0,
      custom_foreign_difference: -expectedFx,
      ...(rate ? { effective_exchange_rate: rate } : {}),
    };
  };

  rowBalances.forEach((detail) => {
    if (rows.has(detail.mode_of_payment)) return;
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
    } else {
      (blindCashCount ? hidden : rows).set(mode, {
        mode_of_payment: mode,
        opening_amount: 0,
        expected_amount: sales,
        closing_amount: 0,
        difference: 0,
      });
    }
  });

  return {
    visible: Array.from(rows.values()).map(enrichFx),
    hidden: Array.from(hidden.values()).map(enrichFx),
  };
}

interface CloseTokens {
    overShortToken?: string;
    overShortReasonOverride?: string;
    closeOtherToken?: string;
    closeOtherReasonOverride?: string;
    carryToken?: string;
    carryReasonOverride?: string;
}

const POSClosingDialog = ({ targetContext, open, onOpenChange, onClosingSubmitted, onOpenCheck, mandatory, requiredOpeningId, onRequiredOpeningMissing }: POSClosingDialogProps) => {
  const store = usePOSStore();
  const posProfile = targetContext?.profile ?? store.posProfile;
  const shift = !targetContext && store.latestShift && store.latestShift.profile === store.posProfile
    ? store.latestShift.data
    : (!targetContext ? store.posProfile : null);
  const shiftState = useShiftState(shift);
  const currency = store.currency;
  const paymentModes = useMemo(() => targetContext?.modes.map(m => m.mode_of_payment) ?? store.paymentModes ?? NO_PAYMENT_MODES, [targetContext, store.paymentModes]);
  const paymentModeDetails = useMemo(() => targetContext
    ? Object.fromEntries(targetContext.modes.map(m => [m.mode_of_payment, m]))
    : store.paymentModeDetails, [targetContext, store.paymentModeDetails]);
  const tillCurrency = posProfile?.currency || currency;
  const { user } = useRootStore();
  const profileBlind = isBlindCashCount(posProfile);
  const [countWithoutInvoices, setCountWithoutInvoices] = useState(false);
  const blindCashCount = profileBlind || countWithoutInvoices;
  // Roles configured on the POS Profile do not see totals/expected amounts (display only).
  const roleMasked = !targetContext && shouldMaskAmounts(user, store.posProfile);
  const maskAmounts = targetContext ? blindCashCount : roleMasked;

  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [availableOpenTills, setAvailableOpenTills] = useState<OpenTillRow[]>([]);
  const [openingEntry, setOpeningEntry] = useState<OpenTillRow | null>(null);
  const [closePreview, setClosePreview] = useState<TillClosePreview | null>(null);
  const [isSubCashier, setIsSubCashier] = useState(false);
  const [periodEndDate, setPeriodEndDate] = useState<Date>(new Date());
  const [invoiceCount, setInvoiceCount] = useState(0);
  const [totals, setTotals] = useState<SettlementTieOutTotals>(EMPTY_TIEOUT_TOTALS);
  const [rows, setRows] = useState<ClosingPaymentSummary[]>([]);
  // Sales-only tenders hidden by blind count; reconciled at zero count on submit.
  const [hiddenRows, setHiddenRows] = useState<ClosingPaymentSummary[]>([]);
  const activeRequest = useRef({name: '', session: 0});
  const [recovery, setRecovery] = useState<{name: string; closing: ExistingTillClosing | null} | null>(null);
  const existingClosing = recovery?.name === openingEntry?.name ? recovery?.closing : null;
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [openingBill, setOpeningBill] = useState(false);
  const openingBillRef = useRef(false);
  const [showValidation, setShowValidation] = useState(false);
  const [revealRequest, setRevealRequest] = useState<{ id: string; seq: number } | null>(null);
  useEffect(() => {
    if (revealRequest) revealField(revealRequest.id);
  }, [revealRequest]);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [pendingCashMovements, setPendingCashMovements] = useState(0);
  const [overShortReason, setOverShortReason] = useState('');
  const [jobSummary, setJobSummary] = useState<ShiftJobSummaryRow[]>([]);
  const [tipRows, setTipRows] = useState<ShiftTipDeclarationRow[]>([]);
  const [touchedTipUsers, setTouchedTipUsers] = useState<Set<string>>(new Set());
  const [requireTipDeclaration, setRequireTipDeclaration] = useState(false);
  const [tipCurrencyPrecision, setTipCurrencyPrecision] = useState<number>(2);
  const [blindVarianceMessage, setBlindVarianceMessage] = useState<string | null>(null);
  const [showForceClose, setShowForceClose] = useState(false);
  const [forceCloseReason, setForceCloseReason] = useState('');
  const [discardPendingOnForce, setDiscardPendingOnForce] = useState(false);
  const [closeOtherToken, setCloseOtherToken] = useState<string | null>(null);
  const [closeOtherReason, setCloseOtherReason] = useState<string | null>(null);
  const [carryTokens, setCarryTokens] = useState<CloseTokens>();
  const [pendingCloseApproval, setPendingCloseApproval] = useState<null | {
    kind: 'over_short_close' | 'close_other_till' | 'force_close' | 'carry_open_checks' | 'reopen_failed_close';
    claimReason: string;
    needsPicker: boolean;
  }>(null);
  // Set once the close submission (Sub POS Closing / POS Closing Entry) has
  // succeeded. Per plan decision D8, the Closing checklist gate hangs off
  // this success -- not off validatePOSClose() -- so it renders in place of
  // the closing form until the cashier clears it.
  const [showClosingChecklist, setShowClosingChecklist] = useState(false);
  // True when the Closing checklist gate fired BEFORE the close submission.
  // The grillax validations reject POS Closing Entry creation while
  // role-based Closing goals are pending, so in this mode completing the
  // checklist must resume the close submission (and the post-close skip
  // hatch must not render -- the checklist is not optional here).
  const [preCloseGate, setPreCloseGate] = useState(false);
  // Modes the cashier has explicitly entered a closing amount for (Fix 2:
  // a blank input must not silently count as "reviewed and zero").
  const [touchedModes, setTouchedModes] = useState<Set<string>>(new Set());
  // Tracks a create-but-not-yet-submitted Sub POS Closing / POS Closing
  // Entry doc name so a retry after a failed submit re-submits the same
  // doc instead of creating a duplicate draft (Fix 3). Cleared only on
  // final success or explicit cancel/dismiss of the dialog.
  const [pendingCloseDoc, setPendingCloseDoc] = useState<{
    name: string;
    kind: 'sub' | 'main';
    openingEntryName: string;
  } | null>(null);
  // Lightweight "Are you sure?" step before the irreversible submit call
  // actually fires (Fix 6).
  const [showConfirm, setShowConfirm] = useState(false);

  const loadEntryDetails = useCallback(
    async (selectedEntry: OpenTillRow, request = {name: selectedEntry.name, session: activeRequest.current.session}) => {
      if (!posProfile || !user) return;
      activeRequest.current = request;
      openingBillRef.current = false;
      setOpeningBill(false);
      setRecovery(null);
      setOpeningEntry(selectedEntry);
      setBlindVarianceMessage(null);
      setCloseOtherToken(null);
      setCloseOtherReason(null);
      setOverShortReason('');
      setShowForceClose(false);
      setShowValidation(false);
      setRevealRequest(null);
      setForceCloseReason('');
      setDiscardPendingOnForce(false);

      const closingOther = selectedEntry.user !== user.name;
      let subCashier = !!targetContext && !closingOther && posProfile.multiple_cashier === 1 && posProfile.owner !== user.name;
      if (!closingOther && posProfile.multiple_cashier === 1 && !targetContext) {
        try {
          const profileStatus = await call.get<{
            message: { owner: string; multiple_cashier: number };
          }>('ury.ury_pos.api.getPosProfile');
          subCashier =
            profileStatus.message.multiple_cashier === 1 &&
            profileStatus.message.owner !== user.name;
        } catch (statusError) {
          console.error('Failed to resolve main-cashier status, falling back to cached profile:', statusError);
          subCashier = posProfile.owner !== user.name;
        }
      }
      if (request !== activeRequest.current) return;
      setIsSubCashier(subCashier);

      const now = await getServerNow();
      if (request !== activeRequest.current) return;
      setPeriodEndDate(now);
      const end = formatDateTime(now);

      let physicalCountOnly = profileBlind;
      const [invoiceResult, cashMovements, entryPreview, tipDeclarationData] = await Promise.all([
        subCashier
          ? getSubCashierPosInvoices(selectedEntry.period_start_date, end, posProfile.name, selectedEntry.user)
          : getMainCashierPosInvoices(selectedEntry.period_start_date, end, posProfile.name, selectedEntry.user)
              .catch(error => {
                // A cashier may request a PIN to close a readable shift without reading its invoices.
                if (!closingOther || !extractServerErrorMessage(error, '').includes('TILL-NOT-HOLDER')) throw error;
                physicalCountOnly = true;
                return [];
              }),
        subCashier
          ? Promise.resolve({ by_mode: {}, pending_count: 0 })
          : getShiftCashMovementTotals(selectedEntry.name),
        getTillClosePreview(posProfile.name, selectedEntry.name),
        subCashier
          ? Promise.resolve(null)
          : getShiftTipDeclarationRows(selectedEntry.name).catch(() => null),
      ]);

      if (request !== activeRequest.current) return;
      physicalCountOnly ||= entryPreview?.blind_close === true;
      const openingBalances = physicalCountOnly || roleMasked
        ? entryPreview?.payment_rows ?? []
        : (await db.getDoc<OpeningEntryDoc>('POS Opening Entry', selectedEntry.name))?.balance_details ?? [];
      if (request !== activeRequest.current) return;
      const preview = subCashier ? null : entryPreview;
      setCountWithoutInvoices(physicalCountOnly);
      setClosePreview(preview);
      if (preview?.pos_opening_entry === selectedEntry.name && preview.existing_closing) {
        setRecovery({name: preview.pos_opening_entry, closing: preview.existing_closing});
      }
      const invoices = Array.isArray(invoiceResult) ? invoiceResult : (invoiceResult?.invoices || []);
      const payments = Array.isArray(invoiceResult) ? undefined : invoiceResult?.payments;
      setInvoiceCount(invoices.length);
      setPendingCashMovements(Math.max(cashMovements.pending_count, preview?.pending_movements_count ?? 0));
      setJobSummary(tipDeclarationData?.job_summary ?? []);
      if (tipDeclarationData && Array.isArray(tipDeclarationData.rows)) {
        setTipRows(tipDeclarationData.rows);
        setRequireTipDeclaration(
          Boolean(
            tipDeclarationData.require_tip_declaration ||
              Number(posProfile.require_tip_declaration ?? 0) === 1,
          ),
        );
        setTipCurrencyPrecision(
          typeof tipDeclarationData.currency_precision === 'number'
            ? tipDeclarationData.currency_precision
            : currencyPrecisionFor(tipDeclarationData.currency || tillCurrency),
        );
      } else {
        setTipRows([]);
        setRequireTipDeclaration(Number(posProfile.require_tip_declaration ?? 0) === 1);
        setTipCurrencyPrecision(currencyPrecisionFor(tillCurrency));
      }
      setTouchedTipUsers(new Set());
      const {
        totals: aggregatedTotals,
        expectedByMode,
        expectedForeignByMode,
        fxCurrencyByMode,
      } = aggregateClosingInvoices(
        invoices,
        payments,
        paymentModes,
        posProfile.payment_mode_accounts,
      );
      Object.values(paymentModeDetails || {}).forEach((cfg) => {
        if (cfg?.mode_of_payment && cfg.custom_tender_currency && cfg.custom_tender_currency !== tillCurrency) {
          fxCurrencyByMode[cfg.mode_of_payment] = cfg.custom_tender_currency;
        }
      });
      Object.entries(cashMovements.by_mode).forEach(([mode, delta]) => {
        const movementAmount = Number(delta) || 0;
        if (movementAmount !== 0) {
          expectedByMode[mode] = (expectedByMode[mode] || 0) + movementAmount;
        }
      });
      setTotals(aggregatedTotals);
      const { visible, hidden } = buildRows(
        openingBalances,
        expectedByMode,
        physicalCountOnly,
        paymentModes,
        expectedForeignByMode,
        fxCurrencyByMode,
        tillCurrency,
      );
      setRows(visible);
      setHiddenRows(hidden);
      setTouchedModes(new Set());
      setOverShortReason('');
      setCloseOtherToken(null);
      setCloseOtherReason(null);
    },
    [posProfile, user, profileBlind, roleMasked, paymentModes, paymentModeDetails, tillCurrency, targetContext],
  );

  const loadClosingDetails = useCallback(async () => {
    if (!posProfile || !user) return;

    const session = activeRequest.current.session;
    setIsLoading(true);
    setLoadError(null);
    setSubmitError(null);

    try {
      if (mandatory && !requiredOpeningId?.trim()) {
        setOpeningEntry(null);
        setLoadError(t('pos.opening.contact_manager'));
        return;
      }
      const listedTills = await listOpenTills(posProfile.name, requiredOpeningId);
      if (session !== activeRequest.current.session) return;
      let eligibleEntries: OpenTillRow[];
      if (requiredOpeningId) {
        if (!listedTills || listedTills.some(entry => entry.name !== requiredOpeningId)) {
          setLoadError(t('pos_closing.load_failed'));
          return;
        }
        eligibleEntries = listedTills;
      } else if (listedTills?.length) {
        eligibleEntries = listedTills;
      } else {
        eligibleEntries = (await getOpenPosOpeningEntries(posProfile.name)).map(entry => ({
          ...entry,
          is_own: entry.user === user.name,
        }));
      }
      if (session !== activeRequest.current.session) return;
      setAvailableOpenTills(eligibleEntries);
      const ownEntry = eligibleEntries.find((entry) => entry.user === user.name) ?? null;
      const chosenEntry = ownEntry ?? eligibleEntries[0] ?? null;

      if (!chosenEntry) {
        setOpeningEntry(null);
        setClosePreview(null);
        setRecovery(null);
        setLoadError(t('pos_closing.no_open_entry'));
        if (requiredOpeningId) onRequiredOpeningMissing?.();
        return;
      }

      await loadEntryDetails(chosenEntry);
    } catch (error) {
      if (session !== activeRequest.current.session) return;
      console.error('Failed to load POS closing details:', error);
      setLoadError(extractServerErrorMessage(error, t('pos_closing.load_failed')));
    } finally {
      if (session === activeRequest.current.session) setIsLoading(false);
    }
  }, [posProfile, user, loadEntryDetails, mandatory, requiredOpeningId, onRequiredOpeningMissing]);

  useEffect(() => {
    if (!open) {
      setRecovery(null);
      openingBillRef.current = false;
      setOpeningBill(false);
      return;
    }
    setSubmitError(null);
    setIsSubmitting(false);
    openingBillRef.current = false;
    setOpeningBill(false);
    void loadClosingDetails();
    return () => {
      activeRequest.current = {name: '', session: activeRequest.current.session + 1};
    };
  }, [open, loadClosingDetails]);

  const handleRowChange = (modeOfPayment: string, closingAmount: number) => {
    setRows((prev) =>
      prev.map((row) =>
        row.mode_of_payment === modeOfPayment ? { ...row, closing_amount: closingAmount } : row
      )
    );
    setTouchedModes((prev) => {
      if (prev.has(modeOfPayment)) return prev;
      const next = new Set(prev);
      next.add(modeOfPayment);
      return next;
    });
  };

  const handleForeignRowChange = (modeOfPayment: string, closingForeignAmount: number) => {
    setRows((prev) =>
      prev.map((row) => {
        if (row.mode_of_payment !== modeOfPayment) return row;
        const expectedFx = Number(row.custom_expected_foreign_amount) || 0;
        const fxDigits = currencyDecimalPlaces(row.custom_tender_currency);
        const fxEps = 0.5 * Math.pow(10, -fxDigits);
        const isZeroVariance = expectedFx > 0 && Math.abs(closingForeignAmount - expectedFx) <= fxEps;
        const cfgRate = Number(paymentModeDetails?.[modeOfPayment]?.exchange_rate) || 0;
        const shiftRate =
          row.effective_exchange_rate ||
          (expectedFx > 0 && row.expected_amount > 0 ? row.expected_amount / expectedFx : cfgRate || 1);
        const baseClosing = isZeroVariance
          ? row.expected_amount
          : roundToCurrencyPrecision(closingForeignAmount * shiftRate, tillCurrency);
        return {
          ...row,
          custom_closing_foreign_amount: closingForeignAmount,
          custom_foreign_difference: isZeroVariance ? 0 : closingForeignAmount - expectedFx,
          closing_amount: baseClosing,
          difference: isZeroVariance ? 0 : roundToCurrencyPrecision(baseClosing - row.expected_amount, tillCurrency),
        };
      }),
    );
    setTouchedModes((prev) => {
      if (prev.has(modeOfPayment)) return prev;
      const next = new Set(prev);
      next.add(modeOfPayment);
      return next;
    });
  };

  const handleTipCashChange = (serverUser: string, rawValue: string) => {
    const parsed = parseFloat(rawValue);
    const factor = 10 ** tipCurrencyPrecision;
    const cleaned = Number.isFinite(parsed)
      ? Math.round(Math.max(0, parsed) * factor) / factor
      : 0;
    setTipRows((prev) =>
      prev.map((row) =>
        row.user === serverUser ? { ...row, declared_cash_tips: cleaned } : row,
      ),
    );
    setTouchedTipUsers((prev) => {
      if (prev.has(serverUser)) return prev;
      const next = new Set(prev);
      next.add(serverUser);
      return next;
    });
  };

  const handleTipRemarksChange = (serverUser: string, remarks: string) => {
    setTipRows((prev) =>
      prev.map((row) => (row.user === serverUser ? { ...row, remarks } : row)),
    );
  };

  const tipInputStep =
    tipCurrencyPrecision === 0 ? '1' : (1 / 10 ** tipCurrencyPrecision).toFixed(tipCurrencyPrecision);
  const tipInputPlaceholder =
    tipCurrencyPrecision === 0 ? '0' : (0).toFixed(tipCurrencyPrecision);
  const handleOpenChange = (next: boolean) => {
    if (isSubmitting) return;
    if (!next) {
      // Explicit cancel/dismiss (Fix 3): a create-but-not-submitted draft
      // is intentionally left as-is server-side, but we stop tracking it
      // here since the user is walking away from this attempt.
      setPendingCloseDoc(null);
      setShowConfirm(false);
      setPreCloseGate(false);
      setPendingCloseApproval(null);
      setBlindVarianceMessage(null);
      setShowForceClose(false);
      setShowValidation(false);
      setRevealRequest(null);
      setOverShortReason('');
      setCloseOtherToken(null);
      setCloseOtherReason(null);
    }
    onOpenChange(next);
  };

  const isClosingOther = closePreview?.close_other?.is_other ?? Boolean(
    openingEntry && user && openingEntry.user !== user.name,
  );

  const soloCloseOther = isClosingOther && closePreview?.close_other?.solo === true;

  const effectiveTolerance: number | null = useMemo(() => {
    if (typeof closePreview?.over_short_tolerance === 'number') {
      return closePreview.over_short_tolerance;
    }
    if (typeof posProfile?.over_short_tolerance === 'number') {
      return posProfile.over_short_tolerance;
    }
    return null;
  }, [closePreview?.over_short_tolerance, posProfile?.over_short_tolerance]);

  const cashVarianceInfo = useMemo(() => {
    if (blindCashCount || effectiveTolerance === null) {
      return { exceeds: false, maxAbsDiff: 0 };
    }
    const modeMeta = posProfile?.payment_mode_meta ?? {};
    const hasMeta = Object.keys(modeMeta).length > 0;
    let maxAbsDiff = 0;
    let hasFxSubUnitVariance = false;
    for (const row of rows) {
      const metaType = modeMeta[row.mode_of_payment]?.type;
      const isFx = Boolean(row.custom_tender_currency && row.custom_tender_currency !== tillCurrency);
      const isCash = hasMeta
        ? metaType
          ? metaType === 'Cash'
          : /^cash$/i.test(row.mode_of_payment)
        : true;
      if (!isCash && !isFx) continue;
      const absDiff = Math.abs(row.closing_amount - row.expected_amount);
      if (absDiff > maxAbsDiff) maxAbsDiff = absDiff;
      if (
        isFx &&
        effectiveTolerance <= 0 &&
        Math.abs((Number(row.custom_closing_foreign_amount) || 0) - (Number(row.custom_expected_foreign_amount) || 0)) >
          0.5 * Math.pow(10, -currencyDecimalPlaces(row.custom_tender_currency))
      ) {
        hasFxSubUnitVariance = true;
      }
    }
    return {
      exceeds: maxAbsDiff > effectiveTolerance + 1e-6 || hasFxSubUnitVariance,
      maxAbsDiff,
    };
  }, [blindCashCount, effectiveTolerance, posProfile?.payment_mode_meta, rows, tillCurrency]);

  const countedPaymentsPayload = useMemo(
    () =>
      [...rows, ...hiddenRows].map((row) => {
        const isFx = Boolean(row.custom_tender_currency && row.custom_tender_currency !== tillCurrency);
        return {
          mode_of_payment: row.mode_of_payment,
          closing_amount: row.closing_amount,
          ...(isFx
            ? {
                custom_closing_foreign_amount: roundToCurrencyPrecision(
                  Number(row.custom_closing_foreign_amount) || 0,
                  row.custom_tender_currency,
                ),
              }
            : {}),
        };
      }),
    [rows, hiddenRows, tillCurrency],
  );

  const carrying = !!closePreview?.open_checks_count && closePreview.open_checks_amount !== undefined;
  const ownShiftOpen = !isClosingOther || availableOpenTills.some(
    (entry) => entry.name !== openingEntry?.name && (entry.is_own ?? entry.user === user?.name),
  );
  const shiftOverdue =
    closePreview?.business_date_state === 'expired' ||
    closePreview?.business_date_state === 'closed' ||
    shiftState === 'expired' ||
    shiftState === 'closed' ||
    isOpeningExpired(shift, Date.now());
  const canOpenBill = Boolean(onOpenCheck) && ownShiftOpen && !shiftOverdue;
  const openChecksSummary = maskAmounts || closePreview?.open_checks_amount == null
    ? t('timeclock.open_checks_count', {count: closePreview?.open_checks_count ?? 0})
    : t('floor.carry_summary', {count: closePreview.open_checks_count, amount: formatCurrency(closePreview.open_checks_amount, tillCurrency)});
  const openBill = async (name: string) => {
    if (openingBillRef.current || isSubmitting) return;
    const request = activeRequest.current;
    openingBillRef.current = true;
    setOpeningBill(true);
    try {
      const check = await findOpenCheck(name);
      if (request === activeRequest.current) onOpenCheck?.(check);
    } catch (error) {
      if (request === activeRequest.current) showToast.error(extractErrorMessage(error, t('checks.load_notice')));
    } finally {
      if (request === activeRequest.current) {
        openingBillRef.current = false;
        setOpeningBill(false);
      }
    }
  };
  const useControlledClose =
    !isSubCashier && (carrying || effectiveTolerance !== null || blindCashCount || closePreview?.blind_close || maskAmounts || isClosingOther);

  const requireOverShortReason = Number(posProfile?.require_over_short_reason ?? 0) === 1;
  const overShortTolerance = Number(posProfile?.over_short_reason_tolerance ?? 0) || 0;
  const needsOverShortReason = useMemo(() => {
    if (!requireOverShortReason || blindCashCount || maskAmounts || rows.length === 0) {
      return false;
    }
    const meta = posProfile?.payment_mode_meta;
    const hasMeta = Boolean(meta && Object.keys(meta).length > 0);
    const cashRows = hasMeta
      ? rows.filter(
          (row) =>
            meta?.[row.mode_of_payment]?.type === 'Cash' ||
            Boolean(row.custom_tender_currency && row.custom_tender_currency !== tillCurrency),
        )
      : rows;
    return cashRows.some(
      (row) =>
        Math.abs(row.closing_amount - row.expected_amount) - overShortTolerance > 0.0001 ||
        (Boolean(row.custom_tender_currency && row.custom_tender_currency !== tillCurrency) &&
          overShortTolerance <= 0 &&
          Math.abs((Number(row.custom_closing_foreign_amount) || 0) - (Number(row.custom_expected_foreign_amount) || 0)) > 0.00001),
    );
  }, [requireOverShortReason, blindCashCount, maskAmounts, rows, posProfile?.payment_mode_meta, overShortTolerance, tillCurrency]);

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

  const hasRows = rows.length > 0;
  const hasActivity = hasRows || invoiceCount > 0;
  const closeUnavailable =
    isSubmitting ||
    openingBill ||
    isLoading ||
    !!loadError ||
    !openingEntry ||
    !hasActivity ||
    hasConsolidationBlocker;
  const cashierLabel = openingEntry?.user_name || openingEntry?.user || '';
  const overShortRequired = !!blindVarianceMessage || needsOverShortReason || cashVarianceInfo.exceeds;
  const validation = validateClosing({
    rowsCount: rows.length, invoiceCount, soloCloseOther, closeOtherReason, cashierLabel, overShortRequired, overShortReason,
    overShortToleranceLabel: blindVarianceMessage ? null : formatCurrency(cashVarianceInfo.exceeds ? effectiveTolerance ?? 0 : overShortTolerance, tillCurrency),
    requireTipDeclaration, tipUsers: tipRows.map(row => row.user), touchedTipUsers,
    zeroRowsWithActivity: rows.some(row => touchedModes.has(row.mode_of_payment) && row.closing_amount === 0 &&
      (row.opening_amount !== 0 || (!blindCashCount && row.expected_amount !== 0))),
    t,
  });
  const issues = validation.blockingIssues;
  const reasonInvalid = showValidation && issues.some(issue => issue.id === 'close_other_reason');
  const overShortInvalid = showValidation && issues.some(issue => issue.id === 'over_short_reason');

  const openCloseApproval = async (
    kind: 'close_other_till' | 'over_short_close' | 'force_close',
  ) => {
    if (kind === 'close_other_till') {
      setPendingCloseApproval({ kind, claimReason: '', needsPicker: true });
      return;
    }
    const privilege = kind === 'over_short_close' ? 'over_short_close' : 'reopen_till';
    const raw = kind === 'over_short_close' ? overShortReason.trim() : forceCloseReason.trim();
    const resolved = await loadActivePosReasonForClaim(privilege, raw);
    setPendingCloseApproval({
      kind,
      claimReason: resolved.claimReason,
      needsPicker: resolved.needsPicker,
    });
  };

  const handleRequestSubmit = () => {
    if (closeUnavailable) return;
    setSubmitError(null);
    if (issues[0]) {
      setShowValidation(true);
      setRevealRequest({ id: issues[0].fieldId, seq: Date.now() });
      return;
    }
    if (isClosingOther && !soloCloseOther && !closeOtherToken) {
      void openCloseApproval('close_other_till');
      return;
    }
    if (cashVarianceInfo.exceeds) {
      void openCloseApproval('over_short_close');
      return;
    }
    if (carrying) { void executeControlledClose(); return; }
    setShowConfirm(true);
  };

  const finishSuccessfulClose = async (openingName: string, nextDefaults?: OpeningFloat[]) => {
    const request = activeRequest.current;
    if (nextDefaults && posProfile) saveOpeningFloat(posProfile.name, nextDefaults);
    await revokeConfirmedOpening(user?.name, openingName);
    if (request !== activeRequest.current) return;
    setPendingCloseDoc(null);
    setCloseOtherToken(null);
    setCloseOtherReason(null);

    if (posProfile?.name) {
      try {
        const { logStatus } = await getChecklist(posProfile.name, 'Closing');
        if (request !== activeRequest.current) return;
        if (logStatus !== 'Complete') {
          setShowClosingChecklist(true);
        } else {
          await onClosingSubmitted?.();
          if (request === activeRequest.current) onOpenChange(false);
        }
      } catch (error) {
        if (request !== activeRequest.current) return;
        console.error('Failed to check closing checklist status:', error);
        setShowClosingChecklist(true);
      }
    } else {
      await onClosingSubmitted?.();
      if (request === activeRequest.current) onOpenChange(false);
    }
  };

  const updateCloseStatus = async (name: string, closingToRetry?: string, request = activeRequest.current) => {
    if (request !== activeRequest.current || request.name !== name) return;
    setIsSubmitting(true);
    setSubmitError(null);
    try {
      let status: TillCloseStatus | undefined;
      if (closingToRetry) {
        try {
          status = await retryTillClose(name, closingToRetry);
        } catch (error) {
          const message = extractServerErrorMessage(error, '');
          if (!/-CLOSE-(?:NOT-FOUND|ALREADY-CLOSED|QUEUED)\]/.test(message)) throw error;
          // The displayed closing changed. Read the opening's current state without retrying its replacement.
        }
      }
      if (request !== activeRequest.current) return;
      if (!status || status.existing_closing?.status === 'Cancelled') {
        status = await getTillCloseStatus(name);
      }
      if (request !== activeRequest.current) return;
      if (status?.pos_opening_entry !== name) throw new Error(t('pos_closing.load_failed'));
      if (status.existing_closing?.status === 'Queued' || status.existing_closing?.status === 'Failed') {
        setRecovery({name, closing: status.existing_closing});
      } else if (status.opening_status === 'Closed') {
        await finishSuccessfulClose(name, status.next_opening_defaults);
      } else if (status.existing_closing) {
        setRecovery({name: status.pos_opening_entry, closing: status.existing_closing});
      } else if (openingEntry?.name === name) {
        await loadEntryDetails(openingEntry, request);
      }
    } catch (error) {
      if (request !== activeRequest.current) return;
      const fallback = t(closingToRetry ? 'pos_closing.retry_failed' : 'pos_closing.load_failed');
      setSubmitError(closingToRetry && existingClosing?.grand_total == null ? fallback : extractServerErrorMessage(error, fallback));
    } finally {
      if (request === activeRequest.current) setIsSubmitting(false);
    }
  };

  const checkSubmittedStatus = async (name: string, request: typeof activeRequest.current) => {
    if (request !== activeRequest.current) return;
    setPendingCloseDoc(null);
    setRecovery({name, closing: null});
    await updateCloseStatus(name, undefined, request);
  };

  const recoverDuplicate = async (error: unknown) => {
    if (!extractServerErrorMessage(error, '').includes('CLOSE-ALREADY-CLOSED')) return false;
    setShowConfirm(false);
    if (openingEntry) await updateCloseStatus(openingEntry.name);
    return true;
  };

  const executeControlledClose = async (tokens?: CloseTokens) => {
    const request = activeRequest.current;
    if (!openingEntry || !posProfile || !user) return;
    if (posProfile.name) {
      try {
        const { logStatus } = await getChecklist(posProfile.name, 'Closing');
        if (request !== activeRequest.current) return;
        if (logStatus !== 'Complete') {
          setPreCloseGate(true);
          setShowClosingChecklist(true);
          return;
        }
      } catch (error) {
        if (request !== activeRequest.current) return;
        console.error('Failed to check closing checklist status:', error);
        setPreCloseGate(true);
        setShowClosingChecklist(true);
        return;
      }
    }

    if (carrying && closePreview.needs_carry_approval && !tokens?.carryToken) {
      setCarryTokens(tokens);
      setPendingCloseApproval({kind: 'carry_open_checks', claimReason: '', needsPicker: false});
      return;
    }
    setShowConfirm(false);
    setIsSubmitting(true);
    setSubmitError(null);
    setBlindVarianceMessage(null);

    try {
      const tipDeclarationsPayload =
        tipRows.length > 0
          ? tipRows.map((row) => ({
              user: row.user,
              employee: row.employee || undefined,
              currency: row.currency || tillCurrency,
              charged_tips_collected: row.charged_tips_collected,
              tips_paid_from_till: row.tips_paid_from_till,
              net_tips_payable: row.net_tips_payable,
              declared_cash_tips: row.declared_cash_tips,
              remarks: row.remarks || '',
            }))
          : undefined;
      await closeTillWithControls({
        carry_open_checks: carrying ? 1 : undefined,
        carry_approval_token: tokens?.carryToken,
        carry_reason: tokens?.carryReasonOverride || undefined,
        pos_profile: posProfile.name,
        pos_opening_entry: openingEntry.name,
        counted_payments: countedPaymentsPayload,
        over_short_reason: tokens?.overShortReasonOverride || overShortReason.trim() || undefined,
        over_short_approval_token: tokens?.overShortToken,
        close_other_approval_token: tokens?.closeOtherToken ?? closeOtherToken ?? undefined,
        close_other_reason: tokens?.closeOtherReasonOverride ?? closeOtherReason ?? undefined,
        period_end_date: formatDateTime(periodEndDate),
        tip_declarations: tipDeclarationsPayload,
      });
      await checkSubmittedStatus(openingEntry.name, request);
    } catch (error) {
      if (request !== activeRequest.current || await recoverDuplicate(error)) return;
      const rawMsg = extractServerErrorMessage(error, t('pos_closing.submit_failed'));
      const rawText = String(readErrorProp(error, 'message') ?? rawMsg);
      if (
        rawText.includes('POS-CLOSE-VARIANCE-APPROVAL') ||
        rawMsg.includes('POS-CLOSE-VARIANCE-APPROVAL') ||
        /outside this till's allowed variance/i.test(rawMsg)
      ) {
        // Backend defers consuming close_other_approval_token until variance checks pass;
        // retain the unburned token so the subsequent over_short_close PIN retry succeeds.
        const retainedOtherToken = tokens?.closeOtherToken ?? closeOtherToken;
        const retainedOtherReason = tokens?.closeOtherReasonOverride ?? closeOtherReason;
        if (retainedOtherToken) {
          setCloseOtherToken(retainedOtherToken);
          setCloseOtherReason(retainedOtherReason ?? null);
        }
        setBlindVarianceMessage(
          rawText.includes('POS-CLOSE-VARIANCE-APPROVAL')
            ? messageToPlainText(rawText)
            : rawMsg,
        );
      } else {
        setCloseOtherToken(null);
        if (!soloCloseOther) setCloseOtherReason(null);
        setSubmitError(rawMsg);
      }
    } finally {
      if (request === activeRequest.current) setIsSubmitting(false);
    }
  };

  const handleConfirmSubmit = async () => {
    const request = activeRequest.current;
    if (!openingEntry || !posProfile || !user) return;
    if (useControlledClose) {
      await executeControlledClose();
      return;
    }

    // Gate on the Closing checklist BEFORE creating the closing doc: the
    // role-based Dependent Checklist validations (grillax port) throw on
    // POS Closing Entry creation while pending goals have no Quality
    // Review, so collecting the checklist first is the only UI path that
    // lets the cashier actually clear the block.
    if (posProfile.name) {
      try {
        const { logStatus } = await getChecklist(posProfile.name, 'Closing');
        if (request !== activeRequest.current) return;
        if (logStatus !== 'Complete') {
          setPreCloseGate(true);
          setShowClosingChecklist(true);
          return;
        }
      } catch (error) {
        if (request !== activeRequest.current) return;
        console.error('Failed to check closing checklist status:', error);
        setPreCloseGate(true);
        setShowClosingChecklist(true);
        return;
      }
    }

    setShowConfirm(false);
    setIsSubmitting(true);
    setSubmitError(null);

    const paymentReconciliation = [...rows, ...hiddenRows].map((row) => ({
      mode_of_payment: row.mode_of_payment,
      opening_amount: row.opening_amount,
      expected_amount: row.expected_amount,
      closing_amount: row.closing_amount,
      // Positive = overage, negative = shortage. Must match the display
      // convention in ClosingPaymentTable (Fix 1).
      difference: row.closing_amount - row.expected_amount,
      ...(row.custom_tender_currency
        ? {
            custom_tender_currency: row.custom_tender_currency,
            custom_expected_foreign_amount: row.custom_expected_foreign_amount ?? 0,
            custom_closing_foreign_amount: row.custom_closing_foreign_amount ?? 0,
            custom_foreign_difference:
              (row.custom_closing_foreign_amount ?? 0) - (row.custom_expected_foreign_amount ?? 0),
          }
        : {}),
    }));

    // Fix 3: if a previous attempt already created the draft doc but the
    // submit call then failed, reuse that doc instead of creating another
    // draft on retry.
    const kind: 'sub' | 'main' = pendingCloseDoc?.kind ?? (isSubCashier ? 'sub' : 'main');

    try {
      let docName = pendingCloseDoc?.name;

      if (!docName) {
        if (kind === 'sub') {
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
          docName = doc.name;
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
            ...(overShortReason.trim() ? { custom_over_short_reason: overShortReason.trim() } : {}),
            ...(tipRows.length > 0
              ? {
                  custom_tip_declarations: tipRows.map((row) => ({
                    user: row.user,
                    employee: row.employee || undefined,
                    currency: row.currency || tillCurrency,
                    charged_tips_collected: row.charged_tips_collected,
                    tips_paid_from_till: row.tips_paid_from_till,
                    net_tips_payable: row.net_tips_payable,
                    declared_cash_tips: row.declared_cash_tips,
                    remarks: row.remarks || '',
                  })),
                }
              : {}),
          });
          docName = doc.name;
        }
        // Persist immediately -- if the submit call below throws, a retry
        // must skip straight to submitting this doc rather than creating
        // a second draft.
        if (request !== activeRequest.current) return;
        setPendingCloseDoc({ name: docName, kind, openingEntryName: openingEntry.name });
      }

      if (kind === 'sub') {
        await submitSubPosClosing(docName);
      } else {
        await submitPosClosingEntry(docName);
        await checkSubmittedStatus(openingEntry.name, request);
        return;
      }

      if (request !== activeRequest.current) return;
      await finishSuccessfulClose(pendingCloseDoc?.openingEntryName ?? openingEntry.name);
    } catch (error) {
      if (request !== activeRequest.current || await recoverDuplicate(error)) return;
      console.error('Failed to submit POS closing:', error);
      setSubmitError(extractServerErrorMessage(error, t('pos_closing.submit_failed')));
    } finally {
      if (request === activeRequest.current) setIsSubmitting(false);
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
    void handleConfirmSubmit();
  };

  // Fix 5: the underlying POS Closing doc is already submitted by the time
  // the checklist gate renders -- completing the checklist itself is just
  // post-close housekeeping, so give the cashier a way out instead of
  // trapping them if they can't finish it right now.
  const handleSkipClosingChecklist = async () => {
    setShowClosingChecklist(false);
    await onClosingSubmitted?.();
    onOpenChange(false);
  };

  const handleManagerApprovedClose = async (result: ManagerApprovalResult) => {
    const request = activeRequest.current;
    const pending = pendingCloseApproval;
    setPendingCloseApproval(null);
    if (!pending || !openingEntry || !posProfile) return;

    if (pending.kind === 'reopen_failed_close') {
      if (!existingClosing || !result.reason) return;
      setSubmitError(null);
      setIsSubmitting(true);
      try {
        await reopenTill({pos_closing_entry: existingClosing.name, reason: result.reason, approval_token: result.token});
        if (request !== activeRequest.current) return;
        setPendingCloseDoc(null);
        setRecovery({name: openingEntry.name, closing: null});
        await updateCloseStatus(openingEntry.name, undefined, request);
      } catch (error) {
        if (request !== activeRequest.current) return;
        setSubmitError(extractServerErrorMessage(error, t('pos_closing.submit_failed')));
      } finally {
        if (request === activeRequest.current) setIsSubmitting(false);
      }
      return;
    }
    if (pending.kind === 'carry_open_checks') {
      await executeControlledClose({...carryTokens, carryToken: result.token, carryReasonOverride: result.reason});
      return;
    }

    if (pending.kind === 'close_other_till') {
      if (cashVarianceInfo.exceeds) {
        setCloseOtherToken(result.token);
        setCloseOtherReason(result.reason || null);
        if (!overShortReason.trim()) {
          setSubmitError(
            t('pos_closing.over_short_reason_required', {
              tolerance: formatCurrency(effectiveTolerance ?? 0, tillCurrency),
            }),
          );
          return;
        }
        await openCloseApproval('over_short_close');
        return;
      }
      await executeControlledClose({
        closeOtherToken: result.token,
        closeOtherReasonOverride: result.reason,
      });
      return;
    }

    if (pending.kind === 'over_short_close') {
      await executeControlledClose({
        overShortToken: result.token,
        overShortReasonOverride: result.reason || pending.claimReason || overShortReason.trim(),
      });
      return;
    }

    if (pending.kind === 'force_close') {
      setIsSubmitting(true);
      setSubmitError(null);
      try {
        await forceCloseTill({
          pos_profile: posProfile.name,
          pos_opening_entry: openingEntry.name,
          counted_payments: countedPaymentsPayload,
          reason: result.reason || pending.claimReason || forceCloseReason.trim(),
          discard_pending_movements: discardPendingOnForce,
          approval_token: result.token,
          over_short_reason: overShortReason.trim() || undefined,
          period_end_date: formatDateTime(periodEndDate),
          tip_declarations:
            tipRows.length > 0
              ? tipRows.map((row) => ({
                  user: row.user,
                  employee: row.employee || undefined,
                  currency: row.currency || tillCurrency,
                  charged_tips_collected: row.charged_tips_collected,
                  tips_paid_from_till: row.tips_paid_from_till,
                  net_tips_payable: row.net_tips_payable,
                  declared_cash_tips: row.declared_cash_tips,
                  remarks: row.remarks || '',
                }))
              : undefined,
        });
        setShowForceClose(false);
        await checkSubmittedStatus(openingEntry.name, request);
      } catch (error) {
        if (request !== activeRequest.current || await recoverDuplicate(error)) return;
        setSubmitError(extractServerErrorMessage(error, t('pos_closing.submit_failed')));
      } finally {
        setIsSubmitting(false);
      }
    }
  };

  const closeApprovalProps = useMemo(() => {
    if (!pendingCloseApproval || !openingEntry || !posProfile) return null;
    if (pendingCloseApproval.kind === 'reopen_failed_close') {
      if (!existingClosing) return null;
      return {
        privilege: 'reopen_till',
        reference: {doctype: 'POS Closing Entry', name: existingClosing.name},
        requireReason: true,
        summaryLines: [t('pos_closing.discard_summary', {closing: existingClosing.name})],
        claim: {action: 'reopen_till', pos_profile: posProfile.name, pos_closing_entry: existingClosing.name,
          pos_opening_entry: openingEntry.name},
      };
    }
    if (pendingCloseApproval.kind === 'carry_open_checks' && closePreview) {
      return {
        privilege: closePreview.carry_privilege ?? 'carry_open_checks',
        reference: {doctype: 'POS Opening Entry', name: openingEntry.name},
        requireReason: undefined,
        summaryLines: [openChecksSummary],
        claim: {action: 'carry_open_checks', pos_profile: posProfile.name, pos_opening_entry: openingEntry.name,
          carried_open_checks: closePreview.open_checks_count},
      };
    }
    if (pendingCloseApproval.kind === 'close_other_till') {
      return {
        privilege: 'close_other_till',
        reference: { doctype: 'POS Opening Entry', name: openingEntry.name },
        requireReason: pendingCloseApproval.needsPicker ? true : undefined,
        summaryLines: [
          t('pos_closing.other_till_notice', {
            cashier: openingEntry.user_name || openingEntry.user,
          }),
          openingEntry.name,
        ],
        claim: {
          action: 'close_other_till',
          pos_profile: posProfile.name,
          pos_opening_entry: openingEntry.name,
          opening_user: openingEntry.user,
        },
      };
    }
    if (pendingCloseApproval.kind === 'over_short_close') {
      const effectiveReason = pendingCloseApproval.claimReason;
      return {
        privilege: 'over_short_close',
        reference: { doctype: 'POS Opening Entry', name: openingEntry.name },
        amount: cashVarianceInfo.maxAbsDiff || undefined,
        requireReason: pendingCloseApproval.needsPicker ? true : undefined,
        summaryLines: [
          t('pos_closing.blind_variance_title'),
          `${t('pos_closing.over_short_reason')}: ${effectiveReason || overShortReason.trim()}`,
        ],
        claim: {
          action: 'over_short_close',
          pos_profile: posProfile.name,
          pos_opening_entry: openingEntry.name,
          counted_payments: countedPaymentsPayload,
          period_end_date: formatDateTime(periodEndDate),
          reason: effectiveReason,
        },
      };
    }
    const effectiveForceReason = pendingCloseApproval.claimReason;
    return {
      privilege: 'reopen_till',
      reference: { doctype: 'POS Opening Entry', name: openingEntry.name },
      requireReason: pendingCloseApproval.needsPicker ? true : undefined,
      summaryLines: [
        t('pos_closing.force_close_title'),
        `${t('pos_closing.force_close_reason')}: ${effectiveForceReason || forceCloseReason.trim()}`,
      ],
      claim: {
        action: 'force_close',
        pos_profile: posProfile.name,
        pos_opening_entry: openingEntry.name,
        reason: effectiveForceReason,
        discard_pending_movements: discardPendingOnForce,
      },
    };
  }, [
    pendingCloseApproval, closePreview, existingClosing,
    openChecksSummary,
    openingEntry,
    posProfile,
    cashVarianceInfo.maxAbsDiff,
    overShortReason,
    countedPaymentsPayload,
    periodEndDate,
    forceCloseReason,
    discardPendingOnForce,
  ]);



  if (showClosingChecklist && posProfile?.name) {
    return (
      <>
        <ChecklistGateDialog
          posProfile={posProfile.name}
          checklistType="Closing"
          onComplete={
            preCloseGate ? handlePreCloseChecklistComplete : handleClosingChecklistComplete
          }
        />
        {/*
          Fix 5: the POS Closing doc is already submitted at this point --
          ChecklistGateDialog is otherwise a non-dismissible full-screen
          overlay (z-50) with no way out except finishing every mandatory
          item. Render an escape hatch above it so the cashier isn't
          stranded if they can't complete the checklist right now. Not
          rendered for the pre-close gate: there the checklist is the
          hard precondition for creating the closing doc at all.
        */}
        {!preCloseGate && (
          <div className="fixed inset-x-0 bottom-6 z-[60] flex justify-center px-4">
            <div className="flex flex-wrap items-center justify-center gap-3 rounded-lg border border-border bg-white px-4 py-3 shadow-xl">
              <p className="text-sm text-gray-700">{t('pos_closing.checklist_skip_hint')}</p>
              <Button variant="outline" size="sm" onClick={handleSkipClosingChecklist}>
                {t('pos_closing.checklist_skip')}
              </Button>
            </div>
          </div>
        )}
      </>
    );
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        variant="xlarge"
        size="4xl"
        onClose={() => handleOpenChange(false)}
        className="flex flex-col max-h-[90vh] overflow-hidden"
      >
        <DialogHeader className="shrink-0 pb-3">
          <DialogTitle>{t('pos_closing.title')}</DialogTitle>
          <DialogDescription>{t('pos_closing.description')}</DialogDescription>
        </DialogHeader>

        <div
          data-testid="pos-closing-scroll-body"
          className="flex-1 min-h-0 overflow-y-auto px-4 sm:px-6 pb-4"
        >
          {isLoading ? (
            <div className="flex items-center justify-center py-12">
              <Spinner message={t('pos_closing.loading')} />
            </div>
          ) : loadError ? (
            <p className="py-8 text-center text-sm text-red-600">{loadError}</p>
          ) : (
            <>
              {(availableOpenTills.length > 1 || (!recovery && isClosingOther)) && openingEntry && (
                <section data-testid="pos-closing-till-context" aria-labelledby="pos-closing-till-context-title"
                  className={cn('mb-4 space-y-2 rounded-lg border p-3', isClosingOther ? 'border-amber-300 bg-amber-50' : 'border-border bg-gray-50')}>
                  {!recovery && isClosingOther && <h3 id="pos-closing-till-context-title" className="flex items-center gap-2 font-semibold text-amber-950">
                    <AlertTriangle aria-hidden className="size-5 shrink-0" />
                    {t(soloCloseOther ? 'pos_closing.close_other_solo_notice' : 'pos_closing.other_till_notice', { cashier: cashierLabel })}
                  </h3>}
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <label id={!recovery && isClosingOther ? undefined : "pos-closing-till-context-title"} htmlFor="pos-closing-till-select" className="text-xs font-semibold text-gray-700">
                      {t('pos_closing.select_till')}
                    </label>
                    <span className="text-sm font-medium text-gray-900">
                      {openingEntry.user_name || openingEntry.user} · {openingEntry.name}
                    </span>
                  </div>
                  {availableOpenTills.length > 1 && (
                    <Select
                      id="pos-closing-till-select"
                      value={openingEntry.name}
                      disabled={isSubmitting || openingBill}
                      onChange={(e) => {
                        const found = availableOpenTills.find((entry) => entry.name === e.target.value);
                        if (!found) return;
                        setIsLoading(true);
                        setSubmitError(null);
                        setRecovery(null);
                        const loading = loadEntryDetails(found);
                        const request = activeRequest.current;
                        void loading.catch(error => {
                          if (request === activeRequest.current) setLoadError(extractServerErrorMessage(error, t('pos_closing.load_failed')));
                        }).finally(() => {
                          if (request === activeRequest.current) setIsLoading(false);
                        });
                      }}
                      className="min-h-11"
                    >
                      {availableOpenTills.map((entry) => (
                        <SelectItem key={entry.name} value={entry.name}>
                          {(entry.user_name || entry.user)} — {entry.name}
                        </SelectItem>
                      ))}
                    </Select>
                  )}
                  {!recovery && soloCloseOther && <div className="space-y-1">
                    <label htmlFor={CLOSE_OTHER_REASON_ID} className="text-xs font-medium text-amber-950 after:ms-0.5 after:text-destructive after:content-['*']">
                      {t('pos_closing.close_other_reason')}
                    </label>
                    <Input id={CLOSE_OTHER_REASON_ID} required aria-required="true"
                      aria-invalid={reasonInvalid ? 'true' : undefined}
                      aria-describedby={cn('pos-closing-close-other-reason-hint', reasonInvalid && 'pos-closing-close-other-reason-error')}
                      variant={reasonInvalid ? 'error' : 'default'} className={cn('h-11 bg-white', reasonInvalid && 'border-destructive')}
                      value={closeOtherReason ?? ''} onChange={event => setCloseOtherReason(event.target.value)}
                      placeholder={t('pos_closing.close_other_reason_placeholder')} />
                    {reasonInvalid && <p id="pos-closing-close-other-reason-error" className="text-xs text-destructive">{t('pos_closing.field_required')}</p>}
                    <p id="pos-closing-close-other-reason-hint" className="text-xs text-amber-950">{t('pos_closing.close_other_reason_hint')}</p>
                  </div>}
                </section>
              )}
              {existingClosing ? <ExistingClosingPanel closing={existingClosing} currency={tillCurrency}
                onDiscard={isSubmitting ? undefined : () => setPendingCloseApproval({
                  kind: 'reopen_failed_close', claimReason: '', needsPicker: true,
                })} /> : recovery ? null : <>
              {open && openingEntry && <ShiftVoidSummary profile={openingEntry.pos_profile} opening={openingEntry.name} currency={posProfile?.currency} />}
              {!blindCashCount && (
              <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-5">
                <div className="rounded-lg border border-border p-3">
                  <p className="text-xs text-gray-500">{t('pos_closing.on_account')}</p>
                  <p className="text-lg font-semibold text-gray-900">
                    {maskAmounts ? MASKED : formatCurrency(totals.onAccount, tillCurrency)}
                  </p>
                </div>
                <div className="rounded-lg border border-border p-3">
                  <p className="text-xs text-gray-500">{t('pos_closing.grand_total')}</p>
                  <p className="text-lg font-semibold text-gray-900">
                    {maskAmounts ? MASKED : formatCurrency(totals.grandTotal, tillCurrency)}
                  </p>
                </div>
                <div className="rounded-lg border border-border p-3">
                  <p className="text-xs text-gray-500">{t('pos_closing.net_total')}</p>
                  <p className="text-lg font-semibold text-gray-900">
                    {maskAmounts ? MASKED : formatCurrency(totals.netTotal, tillCurrency)}
                  </p>
                </div>
                <div className="rounded-lg border border-border p-3">
                  <p className="text-xs text-gray-500">{t('pos_closing.total_qty')}</p>
                  <p className="text-lg font-semibold text-gray-900">{totals.totalQty}</p>
                </div>
                <div className="rounded-lg border border-border p-3">
                  <p className="text-xs text-gray-500">{t('pos_closing.total_invoices')}</p>
                  <p className="text-lg font-semibold text-gray-900">{invoiceCount}</p>
                </div>
              </div>
              )}

              {!blindCashCount && !maskAmounts && invoiceCount > 0 && (
                <section
                  data-testid="pos-closing-tieout-strip"
                  aria-label={t('pos_closing.tieout_title')}
                  className="mb-4 rounded-lg border border-border bg-gray-50/80 px-3.5 py-2.5 text-sm"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold uppercase tracking-wide text-gray-600">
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
                    className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm tabular-nums text-gray-800"
                  >
                    <span data-testid="pos-closing-tieout-tenders" className="font-medium text-gray-900">
                      {t('pos_closing.tieout_tenders_value', {
                        amount: formatCurrency(tieOut.expectedTenders, tillCurrency),
                      })}
                    </span>
                    <span aria-hidden="true" className="text-gray-400">+</span>
                    <span data-testid="pos-closing-tieout-on-account" className="font-medium text-gray-900">
                      {t('pos_closing.tieout_on_account_value', {
                        amount: formatCurrency(
                          tieOut.hasReturnArOffset ? tieOut.grossOnAccount : tieOut.onAccount,
                          tillCurrency,
                        ),
                      })}
                    </span>
                    {tieOut.hasReturnArOffset && (
                      <>
                        <span aria-hidden="true" className="text-gray-400">+</span>
                        <span data-testid="pos-closing-tieout-return-ar" className="font-medium text-gray-900">
                          {t('pos_closing.tieout_return_ar_value', {
                            amount: formatCurrency(tieOut.returnArOffset, tillCurrency),
                          })}
                        </span>
                      </>
                    )}
                    {tieOut.hasWriteOff && (
                      <>
                        <span aria-hidden="true" className="text-gray-400">+</span>
                        <span data-testid="pos-closing-tieout-write-off" className="font-medium text-gray-900">
                          {t('pos_closing.tieout_write_off_value', {
                            amount: formatCurrency(tieOut.writeOff, tillCurrency),
                          })}
                        </span>
                      </>
                    )}
                    <span aria-hidden="true" className="text-gray-400">=</span>
                    <span data-testid="pos-closing-tieout-grand-total" className="font-semibold text-gray-950">
                      {t('pos_closing.tieout_sales_value', {
                        amount: formatCurrency(tieOut.grandTotal, tillCurrency),
                      })}
                    </span>
                  </div>
                  {((totals.onAccountCount > 0 && tieOut.onAccount > 0) || totals.zeroValueCount > 0) && (
                    <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-gray-600">
                      {totals.onAccountCount > 0 && tieOut.onAccount > 0 && (
                        <span data-testid="pos-closing-tieout-on-account-hint">
                          {t('pos_closing.tieout_on_account_hint', { count: totals.onAccountCount })}
                        </span>
                      )}
                      {totals.zeroValueCount > 0 && (
                        <span
                          data-testid="pos-closing-tieout-zero-value"
                          className="inline-flex items-center rounded bg-gray-200/70 px-1.5 py-0.5 font-medium text-gray-700"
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
                    <p className="text-xs font-medium text-red-700">
                      {t('pos_closing.preflight_blocked_hint')}
                    </p>
                  )}
                </div>
              )}

              {hasRows ? (
                <ClosingPaymentTable
                  currency={tillCurrency}
                  rows={rows}
                  touchedModes={touchedModes}
                  onChange={handleRowChange}
                  onForeignChange={handleForeignRowChange}
                  hideExpected={maskAmounts}
                  blindCashCount={blindCashCount}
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
                <p className="py-8 text-center text-sm text-gray-500">
                  {t('pos_closing.no_invoices')}
                </p>
              )}

              {jobSummary.length > 0 && (
                <div className="mt-5 overflow-x-auto rounded-lg border border-border p-4">
                  <h3 className="mb-2 text-sm font-semibold">{t('pos_closing.job_summary')}</h3>
                  <table className="w-full text-sm">
                    <thead>
                      <tr>
                        <th className="text-start">{t('timeclock.job_code')}</th>
                        <th className="text-end">{t('pos_closing.labor_minutes')}</th>
                        <th className="text-end">{t('pos_closing.tip_charged')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {jobSummary.map((row) => (
                        <tr key={row.job_code ?? ''} className="border-t border-border">
                          <td className="py-2">{row.job_code ?? t('pos_closing.job_code_unassigned')}</td>
                          <td className="text-end tabular-nums">{row.labor_minutes}</td>
                          <td className="text-end tabular-nums">{maskAmounts ? '—' : formatCurrency(row.charged_tips, tillCurrency)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {hasActivity && tipRows.length > 0 && (
                <div className="mt-5 rounded-lg border border-border bg-white p-4">
                  <div className="mb-3">
                    <h3 className="text-sm font-semibold text-gray-900">
                      {t('pos_closing.tips_section_title')}
                    </h3>
                    <p className="text-xs text-gray-500 mt-0.5">
                      {t('pos_closing.tips_section_note')}
                    </p>
                  </div>
                  <div className="w-full lg:overflow-x-auto">
                    <table data-testid="pos-closing-tips-table" className="block w-full border-collapse text-sm lg:table">
                      <thead className="hidden lg:table-header-group">
                        <tr className="border-b border-border bg-gray-50">
                          <th className="py-2 px-3 text-start font-semibold text-gray-800">
                            {t('pos_closing.tip_server')}
                          </th>
                          <th className="py-2 px-3 text-end font-semibold text-gray-800">
                            {t('pos_closing.tip_charged')}
                          </th>
                          <th className="py-2 px-3 text-end font-semibold text-gray-800">
                            {t('pos_closing.tip_paid_from_till')}
                          </th>
                          <th className="py-2 px-3 text-end font-semibold text-gray-800">
                            {t('pos_closing.tip_net_payable')}
                          </th>
                          <th className={cn('py-2 px-3 text-center font-semibold text-gray-800', requireTipDeclaration && "after:ms-0.5 after:text-destructive after:content-['*']")}>
                            {t('pos_closing.tip_declared_cash')}
                          </th>
                          <th className="py-2 px-3 text-start font-semibold text-gray-800">
                            {t('pos_closing.tip_remarks')}
                          </th>
                        </tr>
                      </thead>
                      <tbody className="block space-y-3 lg:table-row-group lg:space-y-0">
                        {tipRows.map((row, index) => {
                          const cue = requireTipDeclaration && !touchedTipUsers.has(row.user);
                          const invalid = showValidation && cue;
                          return (
                          <tr key={row.user} className="block rounded-lg border border-border p-3 lg:table-row lg:rounded-none lg:border-0 lg:border-b lg:p-0 lg:last:border-b-0">
                            <td data-label={t('pos_closing.tip_server')} className="block min-w-0 py-1 before:block before:text-start before:text-xs before:text-gray-600 before:content-[attr(data-label)] lg:table-cell lg:px-3 lg:py-2 lg:before:content-none font-medium">
                              {row.full_name}
                            </td>
                            <td data-label={t('pos_closing.tip_charged')} className="block min-w-0 py-1 before:block before:text-start before:text-xs before:text-gray-600 before:content-[attr(data-label)] lg:table-cell lg:px-3 lg:py-2 lg:before:content-none ">
                              {formatCurrency(row.charged_tips_collected, row.currency || tillCurrency)}
                            </td>
                            <td data-label={t('pos_closing.tip_paid_from_till')} className="block min-w-0 py-1 before:block before:text-start before:text-xs before:text-gray-600 before:content-[attr(data-label)] lg:table-cell lg:px-3 lg:py-2 lg:before:content-none ">
                              {formatCurrency(row.tips_paid_from_till, row.currency || tillCurrency)}
                            </td>
                            <td data-label={t('pos_closing.tip_net_payable')} className="block min-w-0 py-1 before:block before:text-start before:text-xs before:text-gray-600 before:content-[attr(data-label)] lg:table-cell lg:px-3 lg:py-2 lg:before:content-none font-medium">
                              {formatCurrency(row.net_tips_payable, row.currency || tillCurrency)}
                            </td>
                            <td data-label={t('pos_closing.tip_declared_cash')} className="block min-w-0 py-1 before:block before:text-start before:text-xs before:text-gray-600 before:content-[attr(data-label)] lg:table-cell lg:px-3 lg:py-2 lg:before:content-none ">
                              <Input
                                id={tipCashInputId(index)}
                                aria-required={requireTipDeclaration ? 'true' : undefined}
                                aria-invalid={invalid ? 'true' : undefined}
                                aria-describedby={invalid ? tipCashInputId(index) + '-error' : undefined}
                                variant={invalid ? 'error' : 'default'}
                                type="number"
                                min="0"
                                step={tipInputStep}
                                aria-label={t('pos_closing.declared_cash_tips_for', { name: row.full_name })}
                                value={
                                  touchedTipUsers.has(row.user) || row.declared_cash_tips > 0
                                    ? String(row.declared_cash_tips)
                                    : ''
                                }
                                onChange={(e) => handleTipCashChange(row.user, e.target.value)}
                                placeholder={tipInputPlaceholder}
                                disabled={isSubmitting}
                                size="sm"
                                className={cn('h-11 w-full text-center lg:h-9 lg:w-28', invalid ? 'border-destructive' : cue && 'border-amber-400')}
                              />
                              {invalid && <p id={tipCashInputId(index) + '-error'} className="text-xs text-destructive">{t('pos_closing.tip_amount_required')}</p>}
                            </td>
                            <td data-label={t('pos_closing.tip_remarks')} className="block min-w-0 py-1 before:block before:text-start before:text-xs before:text-gray-600 before:content-[attr(data-label)] lg:table-cell lg:px-3 lg:py-2 lg:before:content-none ">
                              <Input
                                id={'pos-closing-tip-remarks-' + index}
                                type="text"
                                aria-label={`${t('pos_closing.tip_remarks')} (${row.user})`}
                                value={row.remarks}
                                onChange={(e) => handleTipRemarksChange(row.user, e.target.value)}
                                placeholder={t('pos_closing.tip_remarks_placeholder')}
                                disabled={isSubmitting}
                                size="sm"
                                className="h-11 w-full lg:h-9 lg:w-36"
                              />
                            </td>
                          </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {hasActivity && pendingCashMovements > 0 && (
                <p className="mt-3 text-sm font-medium text-amber-700">
                  {t('pos_closing.pending_cash_movements', { count: pendingCashMovements })}
                </p>
              )}
              {hasActivity && validation.warningMessage && (
                <p className="mt-3 text-sm font-medium text-amber-700">
                  {validation.warningMessage}
                </p>
              )}

              {carrying && <section className="rounded bg-amber-50 p-3">
                <strong>{openChecksSummary}</strong>
                {!!closePreview.open_checks?.length && <ul className="my-2 space-y-2">{closePreview.open_checks.map(check => <li key={check.name} className="flex flex-wrap items-center gap-x-2">
                  {check.restaurant_table && <span className="font-medium">{check.restaurant_table}</span>}
                  {!maskAmounts && check.grand_total != null && <span>{formatCurrency(check.grand_total, tillCurrency)}</span>}
                  <span>{check.name}</span>
                  {canOpenBill && (
                    <Button
                      type="button"
                      variant="outline"
                      className="ms-auto min-h-11 shrink-0"
                      disabled={openingBill || isSubmitting}
                      aria-label={`${t('floor.open_bill')} ${check.restaurant_table || check.name}`}
                      onClick={() => void openBill(check.name)}
                    >
                      {t('floor.open_bill')}
                    </Button>
                  )}
                </li>)}</ul>}
                {canOpenBill && <p className="mt-1">{t('floor.open_check_hint')}</p>}
              </section>}
              {closePreview && closePreview.no_sale_count > 0 && (
                <p className="mt-2 text-xs text-gray-600">
                  {t('pos_closing.no_sale_summary', { count: closePreview.no_sale_count })}
                </p>
              )}

              {hasRows && overShortRequired && !blindVarianceMessage && (
                <div className={cn('mt-4 space-y-1.5', cashVarianceInfo.exceeds && 'rounded-lg border border-amber-300 bg-amber-50 p-3.5')}>
                  {cashVarianceInfo.exceeds && <p className="text-sm font-medium text-amber-900">
                    {t('pos_closing.variance_exceeds_tolerance', { tolerance: formatCurrency(effectiveTolerance ?? 0, tillCurrency) })}
                  </p>}
                  <label htmlFor={OVER_SHORT_REASON_ID} className="text-sm font-medium after:ms-0.5 after:text-destructive after:content-['*']">
                    {t(cashVarianceInfo.exceeds ? 'pos_closing.over_short_reason' : 'pos_closing.over_short_reason_label')}
                  </label>
                  <Input id={OVER_SHORT_REASON_ID} required aria-invalid={overShortInvalid ? 'true' : undefined}
                    aria-describedby={overShortInvalid ? 'pos-closing-over-short-reason-error' : undefined}
                    variant={overShortInvalid ? 'error' : 'default'} value={overShortReason}
                    onChange={event => setOverShortReason(event.target.value)}
                    placeholder={t('pos_closing.over_short_reason_placeholder')} disabled={isSubmitting} />
                  {overShortInvalid && <p id="pos-closing-over-short-reason-error" className="text-xs text-destructive">{t('pos_closing.field_required')}</p>}
                </div>
              )}

              {blindVarianceMessage && (
                <div
                  role="alert"
                  className="mt-4 rounded-lg border border-amber-300 bg-amber-50 p-4 space-y-3"
                >
                  <p className="text-sm font-medium text-amber-950">{blindVarianceMessage}</p>
                  <div className="space-y-1">
                    <label
                      htmlFor={OVER_SHORT_REASON_ID}
                      className="text-xs font-medium text-amber-950"
                    >
                      {t('pos_closing.over_short_reason')}
                    </label>
                    <Input
                      id={OVER_SHORT_REASON_ID}
                      required
                      aria-invalid={overShortInvalid ? 'true' : undefined}
                      aria-describedby={overShortInvalid ? 'pos-closing-over-short-reason-error' : undefined}
                      variant={overShortInvalid ? 'error' : 'default'}
                      type="text"
                      value={overShortReason}
                      onChange={(e) => setOverShortReason(e.target.value)}
                      placeholder={t('pos_closing.over_short_reason_placeholder')}
                      disabled={isSubmitting}
                    />
                    {overShortInvalid && <p id="pos-closing-over-short-reason-error" className="text-xs text-destructive">{t('pos_closing.field_required')}</p>}
                  </div>
                  <div className="flex flex-wrap gap-2 justify-end">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="min-h-11"
                      onClick={() => setBlindVarianceMessage(null)}
                    >
                      {t('pos_closing.recount')}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      className="min-h-11"
                      disabled={!overShortReason.trim() || isSubmitting}
                      onClick={() => void openCloseApproval('over_short_close')}
                    >
                      {t('pos_closing.approve_variance_pin')}
                    </Button>
                  </div>
                </div>
              )}

              {showForceClose && openingEntry && !isSubCashier && (
                <div id="pos-closing-force-close-panel" role="region" aria-labelledby="pos-closing-force-close-title" className="mt-4 rounded-lg border border-red-200 bg-red-50 p-4 space-y-3">
                  <h4 id="pos-closing-force-close-title" className="text-sm font-semibold text-red-900">
                    {t('pos_closing.force_close_title')}
                  </h4>
                  {closePreview && closePreview.open_checks_count > 0 && (
                    <p className="text-sm text-red-800">
                      {t('pos_closing.force_close_open_checks', {
                        count: closePreview.open_checks_count,
                      })}
                    </p>
                  )}
                  {(pendingCashMovements > 0 || (closePreview?.pending_movements_count ?? 0) > 0) && (
                    <label className="flex items-center gap-2 text-xs text-red-900">
                      <Checkbox
                        size="sm"
                        checked={discardPendingOnForce}
                        onChange={(e) => setDiscardPendingOnForce(e.target.checked)}
                      />
                      <span>
                        {t('pos_closing.force_close_discard_pending', {
                          count: Math.max(
                            pendingCashMovements,
                            closePreview?.pending_movements_count ?? 0,
                          ),
                        })}
                      </span>
                    </label>
                  )}
                  <div className="space-y-1">
                    <label
                      htmlFor="pos-closing-force-reason"
                      className="text-xs font-medium text-red-950"
                    >
                      {t('pos_closing.force_close_reason')}
                    </label>
                    <Input
                      id="pos-closing-force-reason"
                      type="text"
                      value={forceCloseReason}
                      onChange={(e) => setForceCloseReason(e.target.value)}
                      placeholder={t('pos_closing.force_close_reason_placeholder')}
                      disabled={isSubmitting}
                    />
                  </div>
                  <div className="flex justify-end gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="min-h-11"
                      onClick={() => setShowForceClose(false)}
                    >
                      {t('common.cancel')}
                    </Button>
                    <Button
                      type="button"
                      variant="destructive"
                      size="sm"
                      className="min-h-11"
                      disabled={!forceCloseReason.trim() || isSubmitting}
                      onClick={() => void openCloseApproval('force_close')}
                    >
                      {t('pos_closing.approve_force_close')}
                    </Button>
                  </div>
                </div>
              )}
              </>}
            </>
          )}
        </div>

        <div className="shrink-0 space-y-2 px-4 sm:px-6 pb-2">
          {parsedSubmitError && (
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
          )}
          {!existingClosing && hasActivity && issues[0] && <MessageStrip id="pos-closing-issues-strip" testId="pos-closing-issues-strip"
            severity={showValidation ? 'error' : 'information'} role="status"
            action={{ label: issues[0].actionLabel, onClick: () => setRevealRequest({ id: issues[0].fieldId, seq: Date.now() }) }}>
            {issues[0].message}
            {issues.length > 1 && <span className="block text-xs">{t('pos_closing.more_issues', { count: issues.length - 1 })}</span>}
          </MessageStrip>}
        </div>

        <DialogFooter data-testid="pos-closing-footer" className="shrink-0 border-t border-border bg-card px-4 py-3 sm:px-6 flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div data-testid="pos-closing-footer-utilities" className="flex items-center justify-between gap-2 sm:justify-start">
            {!isSubCashier && openingEntry && !existingClosing && !recovery && <Button
              type="button" variant="ghost" data-testid="pos-closing-force-close-toggle" aria-expanded={showForceClose}
              aria-controls="pos-closing-force-close-panel" className="min-h-11 gap-1.5 text-destructive hover:bg-red-50 hover:text-destructive"
              onClick={() => {
                setShowForceClose(!showForceClose);
                if (!showForceClose) setRevealRequest({ id: 'pos-closing-force-reason', seq: Date.now() });
              }} disabled={isSubmitting || isLoading}>
              <ShieldAlert aria-hidden className="h-4 w-4" />{t('pos_closing.force_close')}
            </Button>}
            <TillLogout variant="ghost" className="min-h-11 text-gray-600" />
          </div>
          <div data-testid="pos-closing-footer-actions" className="grid grid-cols-2 gap-2 sm:flex sm:justify-end">
            <Button className="min-h-11" variant="outline" onClick={() => handleOpenChange(false)} disabled={isSubmitting}>
              {t('common.cancel')}
            </Button>
            {recovery ? (
              <Button className="min-h-11" disabled={isLoading || isSubmitting} onClick={
                () => updateCloseStatus(recovery.name, existingClosing?.can_retry ? existingClosing.name : undefined)
              }>
                {t(existingClosing?.status === 'Submitted' ? 'pos_closing.done' :
                  existingClosing?.can_retry ? (isSubmitting ? 'pos_closing.retrying' : 'pos_closing.retry_consolidation') :
                  'pos_closing.refresh_status')}
              </Button>
            ) : <Button
              onClick={handleRequestSubmit}
              className="min-h-11"
              aria-describedby={
                issues.length
                  ? 'pos-closing-issues-strip'
                  : hasConsolidationBlocker
                    ? 'pos-closing-consolidation-issues'
                    : undefined
              }
              disabled={closeUnavailable}
            >
              {isSubmitting ? t('pos_closing.submitting') : t(carrying ? 'floor.close_carry' : 'pos_closing.submit')}
            </Button>}
          </div>
        </DialogFooter>
      </DialogContent>

      {closeApprovalProps && posProfile?.name && (
        <ManagerApproval
          open={Boolean(pendingCloseApproval)}
          posProfile={posProfile.name}
          privilege={closeApprovalProps.privilege}
          summaryLines={closeApprovalProps.summaryLines}
          reference={closeApprovalProps.reference}
          claim={closeApprovalProps.claim}
          amount={'amount' in closeApprovalProps ? closeApprovalProps.amount : undefined}
          requireReason={closeApprovalProps.requireReason}
          onApproved={(res) => void handleManagerApprovedClose(res)}
          onCancel={() => setPendingCloseApproval(null)}
        />
      )}

      {showConfirm && (
        <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/50 px-4">
          <div className="w-full max-w-sm rounded-lg bg-white p-6 shadow-xl">
            <h3 className="text-lg font-semibold text-gray-900">
              {t('pos_closing.confirm_title')}
            </h3>
            <p className="mt-2 text-sm text-gray-600">{t('pos_closing.confirm_message')}</p>
            <div className="mt-6 flex justify-end gap-3">
              <Button
                variant="outline"
                onClick={() => setShowConfirm(false)}
                disabled={isSubmitting}
              >
                {t('pos_closing.confirm_back')}
              </Button>
              <Button onClick={handleConfirmSubmit} disabled={isSubmitting}>
                {isSubmitting ? t('pos_closing.submitting') : t('pos_closing.confirm_submit')}
              </Button>
            </div>
          </div>
        </div>
      )}
    </Dialog>
  );
};

function TargetClosingDialog(props: POSClosingDialogProps) {
  const [context, setContext] = useState<TargetContext>();
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    call.get<{message: TargetContext}>('ury.ury_pos.till_controls.get_target_close_context', {
      pos_opening_entry: props.requiredOpeningId,
    }).then(response => { if (active) setContext(response.message); })
      .catch(cause => { if (active) setError(extractServerErrorMessage(cause, t('pos_closing.load_failed'))); });
    return () => { active = false; };
  }, [props.requiredOpeningId]);
  if (context) return <POSClosingDialog {...props} targetContext={context} />;
  return <div className="p-6" role="status">{error || t('pos_closing.loading')}
    <Button className="mx-3" onClick={() => props.onOpenChange(false)}>{t('common.dismiss')}</Button>
  </div>;
}

export default function ClosingDialog(props: POSClosingDialogProps) {
  return props.resolveTarget && props.requiredOpeningId
    ? <TargetClosingDialog key={props.requiredOpeningId} {...props} />
    : <POSClosingDialog {...props} />;
}
