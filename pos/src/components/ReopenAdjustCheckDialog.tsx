import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, BedDouble, Building2, FileWarning, RefreshCw, ShieldCheck, X } from 'lucide-react';
import { Button, Textarea } from '@ury/ui';
import { currencyFractionDigits, parseFrappeError } from '@ury/core';
import { t } from '../i18n';
import {
  isAuthRequiredError,
  listReasons,
  overrideActionErrorMessage,
  type OverrideReason,
} from '../lib/override-api';
import {
  adjustClosedCheck,
  formatMoneyAmount,
  getReturnableCheck,
  reopenClosedCheck,
  type AdjustClosedCheckResponse,
  type AdjustModeRequirement,
  type ReopenClosedCheckResponse,
  type ReturnableCheckResponse,
} from '../lib/void-return-api';
import { extractAuthChallenge } from '../lib/privileged-actions-api';
import { matchesReferencePattern } from '../lib/reference-pattern';
import { useRoomChargeCheck } from '../lib/use-room-charge-check';
import { usePOSStore } from '../store/pos-store';
import ManagerApproval, { type ManagerApprovalResult } from './ManagerApproval';

export interface ReopenAdjustBillSummary {
  name: string;
  pos_profile: string;
  currency: string;
  conversion_rate?: number | null;
  grand_total: number;
  rounded_total: number;
  efris_irn?: string | null;
  efris_status?: string | null;
  room_number?: string | null;
  custom_room_charge_stay?: string | null;
  is_room_charge?: boolean;
  items: Array<{ item_name: string; qty: number; amount: number }>;
  payments: Array<{ mode_of_payment: string; amount: number }>;
}

export interface ReopenAdjustCheckDialogProps {
  open: boolean;
  bill: ReopenAdjustBillSummary;
  initialMode?: 'adjust' | 'reopen';
  availableModes?: string[];
  onCompleted: (result: AdjustClosedCheckResponse | ReopenClosedCheckResponse) => void;
  onClose: () => void;
}

interface RoomOverrideGrant {
  token: string;
  approverName: string;
  reason: string;
  amount: number;
}

const ON_ACCOUNT_TENDER = '__on_account__';

function roundToPrecision(value: number, precision: number): number {
  const digits = Math.max(0, Math.min(6, Math.trunc(precision)));
  const num = Number(value || 0);
  if (!Number.isFinite(num) || num === 0) return 0;
  const factor = 10 ** digits;
  return Number((Math.round((num + Math.sign(num) * 1e-12) * factor) / factor).toFixed(digits));
}

function todayIsoDate(): string {
  const d = new Date();
  return [
    d.getFullYear(),
    String(d.getMonth() + 1).padStart(2, '0'),
    String(d.getDate()).padStart(2, '0'),
  ].join('-');
}

export default function ReopenAdjustCheckDialog({
  open,
  bill,
  initialMode = 'adjust',
  availableModes,
  onCompleted,
  onClose,
}: ReopenAdjustCheckDialogProps) {
  const [mode, setMode] = useState<'adjust' | 'reopen'>(initialMode);
  const [reasons, setReasons] = useState<OverrideReason[]>([]);
  const [selectedReasonCode, setSelectedReasonCode] = useState('');
  const [note, setNote] = useState('');
  const [selectedTender, setSelectedTender] = useState('');
  const [tipInput, setTipInput] = useState('0');
  const [referenceNo, setReferenceNo] = useState('');
  const [referenceDate, setReferenceDate] = useState(todayIsoDate);
  const [roomQuery, setRoomQuery] = useState('');
  const [checkedRoomAmount, setCheckedRoomAmount] = useState<number | null>(null);
  const [roomApproval, setRoomApproval] = useState<RoomOverrideGrant | null>(null);
  const [showRoomOverrideModal, setShowRoomOverrideModal] = useState(false);
  const [onAccountApproval, setOnAccountApproval] = useState<RoomOverrideGrant | null>(null);
  const [showOnAccountOverrideModal, setShowOnAccountOverrideModal] = useState(false);
  const [forceOnAccountOverride, setForceOnAccountOverride] = useState(false);
  const activeRef = useRef(true);
  const [confirmCreditAndRebill, setConfirmCreditAndRebill] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingApproval, setPendingApproval] = useState<{
    privilege: 'adjust_closed_check' | 'reopen_check';
    claim: Record<string, unknown>;
    amount: number;
    approvalAmount?: number;
  } | null>(null);

  const [hydratedCheck, setHydratedCheck] = useState<ReturnableCheckResponse | null>(null);

  const isFiscalised = Boolean(
    hydratedCheck?.is_fiscalised ||
      (bill.efris_irn && bill.efris_irn.trim()) ||
      (bill.efris_status && !['', 'Cancelled'].includes(bill.efris_status.trim())),
  );

  const effectiveProfile = hydratedCheck?.pos_profile || bill.pos_profile;
  const effectiveCurrency = hydratedCheck?.currency || bill.currency;
  const effectivePrecision =
    typeof hydratedCheck?.precision === 'number'
      ? hydratedCheck.precision
      : effectiveCurrency
        ? currencyFractionDigits(effectiveCurrency)
        : 2;
  const rawStoreLookup =
    typeof usePOSStore?.getState === 'function'
      ? (usePOSStore.getState().posProfile as { custom_room_lookup_method?: unknown } | null)?.custom_room_lookup_method
      : undefined;
  const storeRoomLookupMethod = typeof rawStoreLookup === 'string' ? rawStoreLookup : '';
  const effectiveRoomLookupMethod = (
    (typeof hydratedCheck?.room_lookup_method === 'string' ? hydratedCheck.room_lookup_method : '') ||
    storeRoomLookupMethod
  ).trim();

  const tenderModes = useMemo(() => {
    const set = new Set<string>(hydratedCheck?.available_modes || availableModes || []);
    for (const p of hydratedCheck?.original_payments || bill.payments || []) {
      if (p.mode_of_payment) set.add(p.mode_of_payment);
    }
    if (set.size === 0) {
      set.add('Cash');
      set.add('Card');
    }
    return Array.from(set);
  }, [availableModes, bill.payments, hydratedCheck]);

  const adjustModeEntries = useMemo<AdjustModeRequirement[]>(() => {
    if (hydratedCheck?.adjust_modes && hydratedCheck.adjust_modes.length > 0) {
      return hydratedCheck.adjust_modes;
    }
    return tenderModes.map((m) => ({
      mode: m,
      kind: 'cash' as const,
      reason: null,
      currency: effectiveCurrency || null,
    }));
  }, [hydratedCheck, tenderModes, effectiveCurrency]);

  const selectedModeReq = useMemo<AdjustModeRequirement>(
    () =>
      adjustModeEntries.find((entry) => entry.mode === selectedTender) ?? {
        mode: selectedTender,
        kind: 'cash',
        reason: null,
        currency: effectiveCurrency || null,
      },
    [adjustModeEntries, selectedTender, effectiveCurrency],
  );

  const reopenOnlyModes = useMemo(
    () => adjustModeEntries.filter((entry) => entry.kind === 'reopen_only'),
    [adjustModeEntries],
  );
  const isSplitOriginal = (hydratedCheck?.original_payments?.length ?? bill.payments?.length ?? 0) > 1;

  const tipAmount = roundToPrecision(Math.max(0, Number(tipInput || 0) || 0), effectivePrecision);
  const checkTotal = roundToPrecision(
    Number(hydratedCheck?.grand_total ?? bill.rounded_total ?? bill.grand_total ?? 0),
    effectivePrecision,
  );
  const existingTip = roundToPrecision(Math.max(0, Number(hydratedCheck?.charged_tip ?? 0) || 0), effectivePrecision);
  const preTipTotal = roundToPrecision(Math.max(0, checkTotal - existingTip), effectivePrecision);
  const adjustedTotal = roundToPrecision(preTipTotal + tipAmount, effectivePrecision);

  const onAccountMeta = hydratedCheck?.on_account ?? null;
  const canSelectOnAccount = Boolean(onAccountMeta?.selectable);
  const showWalkInOnAccountHint = Boolean(onAccountMeta?.enabled && onAccountMeta?.is_default_customer);
  const isOnAccountSelected = selectedTender === ON_ACCOUNT_TENDER;
  const accountCurrency = (onAccountMeta?.currency || effectiveCurrency || '').trim();
  const accountPrecision = accountCurrency ? currencyFractionDigits(accountCurrency) : effectivePrecision;
  const isFxAccount = Boolean(
    accountCurrency &&
      effectiveCurrency &&
      accountCurrency.toUpperCase() !== effectiveCurrency.toUpperCase(),
  );
  const accountConvRate = isFxAccount
    ? Number(hydratedCheck?.conversion_rate ?? bill.conversion_rate ?? onAccountMeta?.conversion_rate ?? 0)
    : 1;
  const missingAccountFxRate = isFxAccount && !(accountConvRate > 0);
  const rawProposed = isFxAccount && accountConvRate > 0 ? adjustedTotal * accountConvRate : adjustedTotal;
  const rawAccountBalance = Number(onAccountMeta?.balance || 0);
  const rawAccountLimit = Number(onAccountMeta?.limit || 0);
  const rawProjected = rawAccountBalance + rawProposed;
  const proposedInAccountCurrency = roundToPrecision(rawProposed, accountPrecision);
  const accountBalance = roundToPrecision(rawAccountBalance, accountPrecision);
  const accountLimit = roundToPrecision(rawAccountLimit, accountPrecision);
  const projectedBalance = roundToPrecision(rawProjected, accountPrecision);
  const accountAvailable = roundToPrecision(rawAccountLimit - rawAccountBalance, accountPrecision);
  const accountExcess = roundToPrecision(Math.max(0, projectedBalance - accountLimit), accountPrecision);
  const thresholdPrecision = Math.max(accountPrecision, 2);
  const overLimitByBalance =
    roundToPrecision(rawProjected, thresholdPrecision) > roundToPrecision(rawAccountLimit, thresholdPrecision);
  const onAccountOverLimit =
    isOnAccountSelected &&
    Boolean(onAccountMeta?.eligible) &&
    !missingAccountFxRate &&
    (projectedBalance > accountLimit || overLimitByBalance || forceOnAccountOverride);

  const roomCheck = useRoomChargeCheck({
    posProfile: effectiveProfile,
    lookupMethod: effectiveRoomLookupMethod,
    amount: adjustedTotal,
    currency: effectiveCurrency,
  });

  useEffect(() => {
    if (
      selectedModeReq.kind === 'room_charge' &&
      roomCheck.state.status !== 'idle' &&
      roomCheck.state.status !== 'checking' &&
      checkedRoomAmount !== null &&
      Math.abs(checkedRoomAmount - adjustedTotal) > 0.005
    ) {
      setRoomApproval(null);
      setShowRoomOverrideModal(false);
      setCheckedRoomAmount(null);
      roomCheck.reset();
    } else if (roomApproval && roomApproval.amount !== adjustedTotal) {
      setRoomApproval(null);
    }
  }, [selectedModeReq.kind, roomCheck.state.status, roomCheck.reset, checkedRoomAmount, roomApproval, adjustedTotal]);

  useEffect(() => {
    if (onAccountApproval && onAccountApproval.amount !== adjustedTotal) {
      setOnAccountApproval(null);
      setShowOnAccountOverrideModal(false);
    }
  }, [onAccountApproval, adjustedTotal]);

  useEffect(() => {
    activeRef.current = true;
    return () => {
      activeRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!open) return;
    let active = true;
    setMode(initialMode);
    setSelectedReasonCode('');
    setNote('');
    setTipInput('0');
    setReferenceNo('');
    setReferenceDate(todayIsoDate());
    setRoomQuery('');
    setCheckedRoomAmount(null);
    setRoomApproval(null);
    setShowRoomOverrideModal(false);
    setOnAccountApproval(null);
    setShowOnAccountOverrideModal(false);
    setForceOnAccountOverride(false);
    roomCheck.reset();
    setConfirmCreditAndRebill(false);
    setError(null);
    setPendingApproval(null);
    setHydratedCheck(null);
    setSelectedTender(bill.payments?.[0]?.mode_of_payment || availableModes?.[0] || 'Cash');

    // Always hydrate authoritative server metadata (is_fiscalised, pos_profile, precision,
    // available_modes, adjust_modes, original_payments, charged_tip, room_charge, room_lookup_method).
    getReturnableCheck(bill.name)
      .then((res) => {
        if (!active || !res || typeof res !== 'object' || !('invoice' in res)) return;
        setHydratedCheck(res);
        const origMode = res.original_payments?.[0]?.mode_of_payment;
        const modes = res.adjust_modes;
        let initialTender = origMode || res.available_modes?.[0];
        if (modes && modes.length > 0) {
          const origEntry = origMode ? modes.find((m) => m.mode === origMode) : undefined;
          if (origEntry && origEntry.kind !== 'reopen_only') {
            initialTender = origEntry.mode;
          } else {
            const firstSupported = modes.find((m) => m.kind !== 'reopen_only');
            if (firstSupported) initialTender = firstSupported.mode;
          }
        }
        if (initialTender) setSelectedTender(initialTender);
        const resPrecision =
          typeof res.precision === 'number'
            ? res.precision
            : res.currency
              ? currencyFractionDigits(res.currency)
              : effectivePrecision;
        const hydratedTotal = roundToPrecision(
          Number(res.grand_total ?? bill.rounded_total ?? bill.grand_total ?? 0),
          resPrecision,
        );
        if (typeof res.charged_tip === 'number' && res.charged_tip > 0) {
          setTipInput(String(res.charged_tip));
        }
        const prefillRoom = (res.room_charge?.room_number || res.room_number || '').trim();
        if (res.is_room_charge && prefillRoom) {
          setRoomQuery(prefillRoom);
          setCheckedRoomAmount(hydratedTotal);
          roomCheck.prefill({
            reservation: (res.room_charge?.stay || '').trim(),
            guest_name: (res.room_charge?.guest_name || res.customer || '').trim(),
            room: prefillRoom,
            posting_allowed: true,
          });
        }
      })
      .catch(() => {
        // Best-effort hydration; server re-validates on submit.
      });
    return () => {
      active = false;
    };
  }, [open, bill.name, initialMode]);

  useEffect(() => {
    if (!open) return;
    let active = true;
    const priv = mode === 'adjust' ? 'adjust_closed_check' : 'reopen_check';
    listReasons(priv)
      .then((rows) => {
        if (!active) return;
        setReasons(rows);
        setSelectedReasonCode((prev) => (prev && rows.some((r) => r.code === prev) ? prev : ''));
      })
      .catch(() => {
        if (active) setReasons([]);
      });
    return () => {
      active = false;
    };
  }, [open, bill.name, mode]);

  const selectedReason = useMemo(
    () => reasons.find((r) => r.code === selectedReasonCode) ?? null,
    [reasons, selectedReasonCode],
  );
  const requiresNote = Boolean(selectedReason && Number(selectedReason.requires_note) === 1);

  const reasonValid =
    reasons.length > 0
      ? Boolean(selectedReason) && (!requiresNote || note.trim().length >= 4)
      : note.trim().length >= 4;
  const fiscalValid = !isFiscalised || confirmCreditAndRebill;

  const referenceValid =
    selectedModeReq.kind !== 'reference' ||
    (referenceNo.trim().length > 0 &&
      (!selectedModeReq.reference_pattern ||
        matchesReferencePattern(referenceNo.trim(), selectedModeReq.reference_pattern)) &&
      (!selectedModeReq.reference_date_required || referenceDate.trim().length > 0));

  const roomChargeValid =
    selectedModeReq.kind !== 'room_charge' ||
    roomCheck.state.status === 'ok' ||
    (roomCheck.state.status === 'override_required' && Boolean(roomApproval?.token));

  const onAccountValid =
    !isOnAccountSelected ||
    (Boolean(onAccountMeta?.eligible) &&
      !missingAccountFxRate &&
      (!onAccountOverLimit || Boolean(onAccountApproval?.token)));

  const tenderValid =
    mode === 'reopen' ||
    (Boolean(selectedTender) &&
      (isOnAccountSelected
        ? onAccountValid
        : selectedModeReq.kind !== 'reopen_only' && referenceValid && roomChargeValid));

  const canSubmit = Boolean(reasonValid && fiscalValid && !submitting && tenderValid);

  function handleModeChange(nextMode: 'adjust' | 'reopen') {
    setMode(nextMode);
    setError(null);
  }

  function handleTenderChange(nextMode: string) {
    setSelectedTender(nextMode);
    setError(null);
    setRoomApproval(null);
    setShowRoomOverrideModal(false);
    setOnAccountApproval(null);
    setShowOnAccountOverrideModal(false);
    setForceOnAccountOverride(false);
    setCheckedRoomAmount(null);
    const entry = adjustModeEntries.find((m) => m.mode === nextMode);
    if (entry?.kind === 'reference' && !referenceDate) {
      setReferenceDate(todayIsoDate());
    }
    if (entry?.kind === 'room_charge' && roomCheck.state.status === 'idle') {
      const prefillRoom = (hydratedCheck?.room_charge?.room_number || hydratedCheck?.room_number || '').trim();
      if (hydratedCheck?.is_room_charge && prefillRoom) {
        setRoomQuery(prefillRoom);
        if (Math.abs(adjustedTotal - checkTotal) <= 0.005) {
          setCheckedRoomAmount(checkTotal);
          roomCheck.prefill({
            reservation: (hydratedCheck.room_charge?.stay || '').trim(),
            guest_name: (hydratedCheck.room_charge?.guest_name || hydratedCheck.customer || '').trim(),
            room: prefillRoom,
            posting_allowed: true,
          });
        }
      }
    }
  }

  async function handleSubmit(approvalToken?: string) {
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    const reasonCode = reasons.length > 0 ? selectedReasonCode : note.trim();
    const trimmedNote = note.trim();
    const creditFlag = isFiscalised && confirmCreditAndRebill;
    const isRoomCharge = !isOnAccountSelected && selectedModeReq.kind === 'room_charge';
    const isReference = !isOnAccountSelected && selectedModeReq.kind === 'reference';
    const rcFields = isRoomCharge ? roomCheck.fields(roomApproval?.token, roomApproval?.reason) : null;

    try {
      if (mode === 'adjust') {
        const payments = isOnAccountSelected ? [] : [{ mode_of_payment: selectedTender, amount: adjustedTotal }];
        const res = await adjustClosedCheck({
          invoiceId: bill.name,
          payments,
          reason: reasonCode,
          note: reasons.length > 0 ? trimmedNote : undefined,
          tipAmount,
          creditAndRebill: creditFlag,
          approvalToken,
          ...(isOnAccountSelected
            ? {
                onAccount: true,
                ...(onAccountApproval?.token
                  ? {
                      onAccountApproval: onAccountApproval.token,
                      onAccountReason: onAccountApproval.reason,
                    }
                  : {}),
              }
            : {}),
          ...(rcFields
            ? {
                roomNumber: rcFields.room_number,
                roomChargeStay: rcFields.room_charge_stay,
                roomChargeApproval: rcFields.room_charge_approval,
                roomChargeReason: rcFields.room_charge_reason,
              }
            : {}),
          ...(isReference
            ? {
                referenceNo: referenceNo.trim(),
                referenceDate: referenceDate.trim() || undefined,
              }
            : {}),
        });
        onCompleted(res);
      } else {
        const res = await reopenClosedCheck({
          invoiceId: bill.name,
          reason: reasonCode,
          note: reasons.length > 0 ? trimmedNote : undefined,
          creditAndRebill: creditFlag,
          approvalToken,
        });
        onCompleted(res);
      }
    } catch (err) {
      const msg = parseFrappeError(err, '') || (err instanceof Error ? err.message : '');
      const challenge = extractAuthChallenge(err);
      const isRoomAuthError =
        challenge?.privilege === 'room_charge_over_limit' ||
        /\b(?:KMR-RC-|POS-RC-)/.test(msg) ||
        (err instanceof Error && /\b(?:KMR-RC-|POS-RC-)/.test(err.message));
      const isOnAccountHardBlock =
        /\b[A-Z][A-Z0-9]{1,9}-CREDIT-00[12356]\b/.test(msg) ||
        (err instanceof Error && /\b[A-Z][A-Z0-9]{1,9}-CREDIT-00[12356]\b/.test(err.message));
      const isOnAccountOverLimitError =
        challenge?.privilege === 'on_account_over_limit' ||
        (!isOnAccountHardBlock &&
          (/\b[A-Z][A-Z0-9]{1,9}-CREDIT-004\b/.test(msg) ||
            (err instanceof Error && /\b[A-Z][A-Z0-9]{1,9}-CREDIT-004\b/.test(err.message))));
      const isOnAccountAuthError =
        isOnAccountOverLimitError ||
        /\b[A-Z][A-Z0-9]{1,9}-CREDIT-\d{3}\b/.test(msg) ||
        (err instanceof Error && /\b[A-Z][A-Z0-9]{1,9}-CREDIT-\d{3}\b/.test(err.message));
      if (isRoomAuthError) {
        setRoomApproval(null);
        setShowRoomOverrideModal(false);
        setCheckedRoomAmount(null);
        roomCheck.reset();
        setError(msg || overrideActionErrorMessage(err) || t('void_return.reopen_failed'));
      } else if (isOnAccountOverLimitError) {
        setOnAccountApproval(null);
        setForceOnAccountOverride(true);
        let refreshedEligible = Boolean(onAccountMeta?.eligible);
        try {
          const fresh = await getReturnableCheck(bill.name);
          if (activeRef.current && fresh && typeof fresh === 'object' && 'invoice' in fresh) {
            setHydratedCheck(fresh);
            refreshedEligible = Boolean(fresh.on_account?.eligible);
          }
        } catch {
          // Keep existing metadata and still reveal the override flow.
        }
        if (activeRef.current) {
          setShowOnAccountOverrideModal(refreshedEligible);
          setError(msg || overrideActionErrorMessage(err) || t('void_return.reopen_failed'));
        }
      } else if (isOnAccountAuthError) {
        setOnAccountApproval(null);
        setForceOnAccountOverride(false);
        setShowOnAccountOverrideModal(false);
        void getReturnableCheck(bill.name)
          .then((fresh) => {
            if (activeRef.current && fresh && typeof fresh === 'object' && 'invoice' in fresh) {
              setHydratedCheck(fresh);
            }
          })
          .catch(() => {});
        setError(msg || overrideActionErrorMessage(err) || t('void_return.reopen_failed'));
      } else if (!approvalToken && isAuthRequiredError(msg || err)) {
        if (mode === 'adjust') {
          const adjustClaim: Record<string, unknown> = {
            original_invoice: bill.name,
            payments: isOnAccountSelected ? [] : [{ mode_of_payment: selectedTender, amount: adjustedTotal }],
            tip_amount: tipAmount,
            credit_and_rebill: creditFlag ? 1 : 0,
            reason: selectedReason?.code || reasonCode,
            note: reasons.length > 0 ? trimmedNote : '',
          };
          if (isRoomCharge && rcFields) {
            adjustClaim.room_number = rcFields.room_number;
            adjustClaim.room_charge_stay = rcFields.room_charge_stay;
          }
          if (isOnAccountSelected) {
            adjustClaim.on_account = 1;
            adjustClaim.customer = onAccountMeta?.customer || hydratedCheck?.customer || '';
          }
          setPendingApproval({
            privilege: 'adjust_closed_check',
            amount: adjustedTotal,
            approvalAmount: extractAuthChallenge(err)?.amount ?? undefined,
            claim: adjustClaim,
          });
        } else {
          setPendingApproval({
            privilege: 'reopen_check',
            amount: checkTotal,
            approvalAmount: extractAuthChallenge(err)?.amount ?? undefined,
            claim: {
              original_invoice: bill.name,
              grand_total: checkTotal,
              credit_and_rebill: creditFlag ? 1 : 0,
              reason: selectedReason?.code || reasonCode,
              note: reasons.length > 0 ? trimmedNote : '',
            },
          });
        }
      } else {
        setError(overrideActionErrorMessage(err) || msg || t('void_return.reopen_failed'));
      }
    } finally {
      setSubmitting(false);
    }
  }

  function handleApproved(result: ManagerApprovalResult) {
    setPendingApproval(null);
    void handleSubmit(result.token);
  }

  if (!open) return null;

  const overrideCandidate =
    roomCheck.state.status === 'override_required' ? roomCheck.state.candidate : null;

  return (
    <>
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-3"
        role="dialog"
        aria-modal="true"
        aria-label={t('void_return.reopen_adjust_title')}
      >
        <div className="w-full max-w-lg rounded-xl bg-white shadow-xl border border-gray-200 overflow-hidden">
          <div className="flex items-center justify-between border-b border-gray-200 px-4 py-3">
            <div className="flex items-center gap-2 min-w-0">
              <RefreshCw className="h-5 w-5 text-blue-700 shrink-0" />
              <h2 className="text-base font-semibold text-gray-900 truncate">
                {t('void_return.reopen_adjust_title')} · {bill.name}
              </h2>
            </div>
            <button
              type="button"
              onClick={onClose}
              aria-label={t('common.close')}
              className="rounded-lg p-2 text-gray-500 hover:bg-gray-100 min-h-[44px] min-w-[44px] flex items-center justify-center"
            >
              <X className="h-5 w-5" />
            </button>
          </div>

          <div className="p-4 space-y-4 max-h-[75vh] overflow-y-auto">
            <div className="grid grid-cols-2 gap-2" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={mode === 'adjust'}
                onClick={() => handleModeChange('adjust')}
                className={`min-h-[44px] rounded-lg border px-3 py-2 text-sm font-medium ${
                  mode === 'adjust'
                    ? 'border-blue-600 bg-blue-50 text-blue-900'
                    : 'border-gray-200 bg-white text-gray-700'
                }`}
              >
                {t('void_return.mode_adjust_tender')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === 'reopen'}
                onClick={() => handleModeChange('reopen')}
                className={`min-h-[44px] rounded-lg border px-3 py-2 text-sm font-medium ${
                  mode === 'reopen'
                    ? 'border-blue-600 bg-blue-50 text-blue-900'
                    : 'border-gray-200 bg-white text-gray-700'
                }`}
              >
                {t('void_return.mode_reopen_check')}
              </button>
            </div>

            {mode === 'adjust' ? (
              <div className="space-y-3 rounded-lg border border-gray-200 bg-gray-50 p-3">
                <p className="text-xs text-gray-600">{t('void_return.adjust_items_locked_hint')}</p>
                {hydratedCheck?.is_on_account && (
                  <div className="rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs font-medium text-amber-950">
                    {t('void_return.current_tender_on_account')}
                  </div>
                )}
                <div className="space-y-1.5">
                  <label htmlFor="adjust-tender-select" className="block text-sm font-medium text-gray-700">
                    {t('void_return.replacement_tender_label')}
                  </label>
                  <select
                    id="adjust-tender-select"
                    value={selectedTender}
                    onChange={(e) => handleTenderChange(e.target.value)}
                    disabled={submitting}
                    className="w-full min-h-[44px] rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm"
                  >
                    {adjustModeEntries.map((entry) => (
                      <option
                        key={entry.mode}
                        value={entry.mode}
                        disabled={entry.kind === 'reopen_only'}
                      >
                        {entry.mode}
                      </option>
                    ))}
                    {canSelectOnAccount && (
                      <option value={ON_ACCOUNT_TENDER}>{t('void_return.on_account_option')}</option>
                    )}
                  </select>
                </div>

                {(reopenOnlyModes.length > 0 || isSplitOriginal || showWalkInOnAccountHint) && (
                  <div className="rounded-lg border border-blue-200 bg-blue-50/70 p-2.5 text-xs text-blue-950 space-y-2">
                    {isSplitOriginal && <p>{t('void_return.split_tender_use_reopen')}</p>}
                    {reopenOnlyModes.length > 0 && (
                      <p>
                        {t('void_return.adjust_mode_reopen_only_hint', {
                          mode: reopenOnlyModes.map((m) => m.mode).join(', '),
                        })}
                      </p>
                    )}
                    {showWalkInOnAccountHint && <p>{t('void_return.on_account_named_customer_hint')}</p>}
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="min-h-[36px] bg-white"
                      onClick={() => handleModeChange('reopen')}
                      disabled={submitting}
                    >
                      {t('void_return.switch_to_reopen')}
                    </Button>
                  </div>
                )}

                {isOnAccountSelected && onAccountMeta && (
                  <div className="space-y-2 rounded-lg border border-blue-200 bg-white p-3">
                    <div className="flex items-center gap-1.5 text-sm font-semibold text-gray-900">
                      <Building2 className="h-4 w-4 text-blue-700 shrink-0" />
                      <span>{t('void_return.on_account_panel_title')}</span>
                    </div>
                    {!onAccountMeta.eligible ? (
                      <>
                        <p className="text-xs font-medium text-gray-900">
                          {onAccountMeta.customer_name || onAccountMeta.customer}
                        </p>
                        <div
                          role="alert"
                          className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-2.5 py-2 text-xs text-red-800"
                        >
                          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                          <span>{onAccountMeta.reason || t('void_return.reopen_failed')}</span>
                        </div>
                      </>
                    ) : missingAccountFxRate ? (
                      <>
                        <p className="text-xs font-medium text-gray-900">
                          {onAccountMeta.customer_name || onAccountMeta.customer}
                        </p>
                        <div
                          role="alert"
                          className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-2.5 py-2 text-xs text-red-800"
                        >
                          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                          <span>{t('void_return.on_account_fx_rate_missing')}</span>
                        </div>
                      </>
                    ) : (
                      <>
                        <p className="text-xs text-gray-600">
                          {t('void_return.on_account_credit_summary', {
                            limit: formatMoneyAmount(accountLimit, accountCurrency, accountPrecision),
                            balance: formatMoneyAmount(accountBalance, accountCurrency, accountPrecision),
                            available: formatMoneyAmount(accountAvailable, accountCurrency, accountPrecision),
                          })}
                        </p>
                        {onAccountOverLimit ? (
                          <div className="space-y-2 rounded-md border border-amber-300 bg-amber-50 p-2.5 text-xs text-amber-950">
                            <p className="font-medium">
                              {onAccountMeta.customer_name || onAccountMeta.customer} ·{' '}
                              {t('void_return.on_account_over_limit_hint', {
                                excess: formatMoneyAmount(accountExcess, accountCurrency, accountPrecision),
                              })}
                            </p>
                            {onAccountApproval ? (
                              <div className="flex items-center gap-1.5 text-emerald-900 font-medium">
                                <ShieldCheck className="h-4 w-4 shrink-0" />
                                <span>
                                  {t('void_return.on_account_override_approved', {
                                    approver: onAccountApproval.approverName,
                                  })}
                                </span>
                              </div>
                            ) : (
                              <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                className="min-h-[36px] bg-white"
                                onClick={() => setShowOnAccountOverrideModal(true)}
                                disabled={submitting}
                              >
                                {t('void_return.on_account_request_override')}
                              </Button>
                            )}
                          </div>
                        ) : (
                          <div className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-2.5 py-2 text-xs font-medium text-emerald-900">
                            <ShieldCheck className="h-4 w-4 shrink-0" />
                            <span>
                              {t('void_return.on_account_target', {
                                customer: onAccountMeta.customer_name || onAccountMeta.customer || '',
                                available: formatMoneyAmount(accountAvailable, accountCurrency, accountPrecision),
                              })}
                            </span>
                          </div>
                        )}
                      </>
                    )}
                  </div>
                )}

                {!isOnAccountSelected && selectedModeReq.kind === 'reference' && (
                  <div className="grid gap-3 sm:grid-cols-2 rounded-lg border border-gray-200 bg-white p-3">
                    <div className="space-y-1">
                      <label htmlFor="adjust-reference-no" className="block text-sm font-medium text-gray-700">
                        {selectedModeReq.reference_label || t('void_return.reference_number_label')}
                      </label>
                      <input
                        id="adjust-reference-no"
                        type="text"
                        value={referenceNo}
                        placeholder={selectedModeReq.reference_placeholder || ''}
                        onChange={(e) => setReferenceNo(e.target.value)}
                        disabled={submitting}
                        className="w-full min-h-[44px] rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm"
                      />
                    </div>
                    <div className="space-y-1">
                      <label htmlFor="adjust-reference-date" className="block text-sm font-medium text-gray-700">
                        {t('void_return.reference_date_label')}
                      </label>
                      <input
                        id="adjust-reference-date"
                        type="date"
                        value={referenceDate}
                        onChange={(e) => setReferenceDate(e.target.value)}
                        disabled={submitting}
                        className="w-full min-h-[44px] rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm"
                      />
                    </div>
                  </div>
                )}

                {!isOnAccountSelected && selectedModeReq.kind === 'room_charge' && (
                  <div className="space-y-2.5 rounded-lg border border-blue-200 bg-white p-3">
                    <div className="flex items-center gap-1.5 text-sm font-semibold text-gray-900">
                      <BedDouble className="h-4 w-4 text-blue-700 shrink-0" />
                      <span>{t('void_return.room_charge_panel_title')}</span>
                    </div>
                    <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
                      <div className="flex-1 space-y-1">
                        <label htmlFor="adjust-room-input" className="block text-xs font-medium text-gray-700">
                          {t('void_return.room_or_surname_label')}
                        </label>
                        <input
                          id="adjust-room-input"
                          type="text"
                          value={roomQuery}
                          onChange={(e) => {
                            setRoomQuery(e.target.value);
                            setRoomApproval(null);
                            setCheckedRoomAmount(null);
                            roomCheck.reset();
                          }}
                          disabled={submitting || roomCheck.state.status === 'checking'}
                          className="w-full min-h-[44px] rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm"
                        />
                      </div>
                      <Button
                        type="button"
                        variant="outline"
                        className="min-h-[44px]"
                        disabled={
                          submitting ||
                          roomCheck.state.status === 'checking' ||
                          !roomQuery.trim() ||
                          !effectiveRoomLookupMethod
                        }
                        onClick={() => {
                          setRoomApproval(null);
                          setCheckedRoomAmount(adjustedTotal);
                          void roomCheck.check(roomQuery);
                        }}
                      >
                        {roomCheck.state.status === 'checking'
                          ? t('common.loading')
                          : t('void_return.check_room')}
                      </Button>
                    </div>

                    {roomCheck.state.status === 'idle' && (
                      <p className="text-xs text-gray-600">{t('void_return.room_charge_needs_check')}</p>
                    )}

                    {roomCheck.state.status === 'choose' && (
                      <fieldset className="space-y-1.5 rounded-md border border-blue-200 bg-blue-50/50 p-2.5">
                        <legend className="text-xs font-semibold text-blue-950 px-1">
                          {t('void_return.choose_sharer')}
                        </legend>
                        {roomCheck.state.matches.map((cand) => (
                          <label
                            key={`${cand.reservation}-${cand.room}`}
                            className="flex items-center gap-2 rounded-md border border-gray-200 bg-white px-2.5 py-2 text-sm cursor-pointer hover:bg-blue-50"
                          >
                            <input
                              type="radio"
                              name="adjust-room-sharer"
                              value={cand.reservation}
                              onChange={() => {
                                setRoomApproval(null);
                                roomCheck.choose(cand);
                              }}
                              className="h-4 w-4"
                            />
                            <span className="font-medium text-gray-900">{cand.guest_name || cand.reservation}</span>
                            <span className="text-xs text-gray-500">· {cand.room}</span>
                          </label>
                        ))}
                      </fieldset>
                    )}

                    {roomCheck.state.status === 'ok' && (
                      <div className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-2.5 py-2 text-xs font-medium text-emerald-900">
                        <ShieldCheck className="h-4 w-4 shrink-0" />
                        <span>
                          {t('void_return.room_charge_target', {
                            guest: roomCheck.state.candidate.guest_name || roomCheck.state.candidate.reservation,
                            room: roomCheck.state.candidate.room,
                          })}
                        </span>
                      </div>
                    )}

                    {roomCheck.state.status === 'override_required' && (
                      <div className="space-y-2 rounded-md border border-amber-300 bg-amber-50 p-2.5 text-xs text-amber-950">
                        <p className="font-medium">{roomCheck.state.message}</p>
                        {roomApproval ? (
                          <div className="flex items-center gap-1.5 text-emerald-900 font-medium">
                            <ShieldCheck className="h-4 w-4 shrink-0" />
                            <span>
                              {t('void_return.room_charge_target', {
                                guest: roomCheck.state.candidate.guest_name || roomCheck.state.candidate.reservation,
                                room: roomCheck.state.candidate.room,
                              })}
                            </span>
                          </div>
                        ) : (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            className="min-h-[36px] bg-white"
                            onClick={() => setShowRoomOverrideModal(true)}
                            disabled={submitting}
                          >
                            {t('payment.request_room_override')}
                          </Button>
                        )}
                      </div>
                    )}

                    {roomCheck.state.status === 'blocked' && (
                      <div
                        role="alert"
                        className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-2.5 py-2 text-xs text-red-800"
                      >
                        <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                        <span>{roomCheck.state.message}</span>
                      </div>
                    )}
                  </div>
                )}

                <div className="space-y-1.5">
                  <label htmlFor="adjust-tip-input" className="block text-sm font-medium text-gray-700">
                    {t('void_return.tip_amount_label')}
                  </label>
                  <input
                    id="adjust-tip-input"
                    type="number"
                    min="0"
                    step="any"
                    value={tipInput}
                    onChange={(e) => {
                      setTipInput(e.target.value);
                      setForceOnAccountOverride(false);
                    }}
                    disabled={submitting}
                    className="w-full min-h-[44px] rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm"
                  />
                </div>
                <div className="flex justify-between text-sm font-semibold text-gray-900 pt-1 border-t border-gray-200">
                  <span>{t('void_return.adjusted_total_label')}</span>
                  <span>{formatMoneyAmount(adjustedTotal, effectiveCurrency, effectivePrecision)}</span>
                </div>
              </div>
            ) : (
              <div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm text-blue-950">
                {t('void_return.reopen_check_explanation')}
              </div>
            )}

            {isFiscalised && (
              <label className="flex items-start gap-3 rounded-lg border border-amber-300 bg-amber-50 p-3 cursor-pointer">
                <input
                  type="checkbox"
                  checked={confirmCreditAndRebill}
                  onChange={(e) => setConfirmCreditAndRebill(e.target.checked)}
                  disabled={submitting}
                  className="mt-1 h-4 w-4 rounded border-amber-500"
                />
                <span className="text-sm text-amber-950">
                  <span className="font-semibold flex items-center gap-1.5">
                    <FileWarning className="h-4 w-4" />
                    {t('void_return.fiscal_reopen_confirm_label')}
                  </span>
                  <span className="text-xs text-amber-800 block mt-0.5">
                    {t('void_return.fiscal_reopen_confirm_hint')}
                  </span>
                </span>
              </label>
            )}

            <div className="space-y-1.5">
              <label htmlFor="reopen-reason-select" className="block text-sm font-medium text-gray-700">
                {t('void_return.reason_label')}
              </label>
              {reasons.length > 0 ? (
                <select
                  id="reopen-reason-select"
                  value={selectedReasonCode}
                  onChange={(e) => setSelectedReasonCode(e.target.value)}
                  disabled={submitting}
                  className="w-full min-h-[44px] rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900"
                >
                  <option value="">{t('void_return.choose_reason')}</option>
                  {reasons.map((r) => (
                    <option key={r.code} value={r.code}>
                      {r.description}
                    </option>
                  ))}
                </select>
              ) : null}
            </div>

            {(reasons.length === 0 || requiresNote || selectedReasonCode) && (
              <div className="space-y-1.5">
                <label htmlFor="reopen-reason-note" className="block text-sm font-medium text-gray-700">
                  {requiresNote || reasons.length === 0
                    ? t('void_return.note_required_label')
                    : t('void_return.note_optional_label')}
                </label>
                <Textarea
                  id="reopen-reason-note"
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder={t('void_return.note_placeholder')}
                  rows={2}
                  disabled={submitting}
                />
              </div>
            )}

            {error && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800"
              >
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                <span>{error}</span>
              </div>
            )}
          </div>

          <div className="flex items-center justify-end gap-2 border-t border-gray-200 px-4 py-3 bg-gray-50">
            <Button type="button" variant="outline" onClick={onClose} disabled={submitting}>
              {t('common.cancel')}
            </Button>
            <Button
              type="button"
              onClick={() => void handleSubmit()}
              disabled={!canSubmit}
            >
              {submitting
                ? t('common.loading')
                : mode === 'adjust'
                  ? t('void_return.apply_adjustment')
                  : t('void_return.confirm_reopen')}
            </Button>
          </div>
        </div>
      </div>

      {showRoomOverrideModal && overrideCandidate && (() => {
        const roomClaimCurrency = overrideCandidate.currency || effectiveCurrency;
        const roomClaimPrecision = roomClaimCurrency
          ? currencyFractionDigits(roomClaimCurrency)
          : effectivePrecision;
        const roomIsFx = Boolean(
          roomClaimCurrency &&
            effectiveCurrency &&
            roomClaimCurrency.toUpperCase() !== effectiveCurrency.toUpperCase(),
        );
        const convRate = Number(hydratedCheck?.conversion_rate ?? bill.conversion_rate ?? 0);
        const roomClaimAmount =
          overrideCandidate.charge_amount !== undefined && overrideCandidate.charge_amount !== null
            ? roundToPrecision(Number(overrideCandidate.charge_amount), roomClaimPrecision)
            : roomIsFx && convRate > 0
              ? roundToPrecision(adjustedTotal * convRate, roomClaimPrecision)
              : roundToPrecision(adjustedTotal, roomClaimPrecision);
        return (
          <ManagerApproval
            open
            posProfile={effectiveProfile}
            privilege="room_charge_over_limit"
            title={t('void_return.room_charge_panel_title')}
            summaryLines={[
              `${bill.name} · ${formatMoneyAmount(adjustedTotal, effectiveCurrency, effectivePrecision)}`,
              t('void_return.room_charge_target', {
                guest: overrideCandidate.guest_name || overrideCandidate.reservation,
                room: overrideCandidate.room,
              }),
            ]}
            reference={{ doctype: 'POS Invoice', name: bill.name }}
            claim={{
              reservation: overrideCandidate.reservation,
              room: overrideCandidate.room,
              amount: roomClaimAmount,
              currency: roomClaimCurrency,
            }}
            amount={roomClaimAmount}
            requireReason
            onApproved={(res) => {
              setRoomApproval({
                token: res.token || '',
                approverName: res.approverName || res.approver || '',
                reason: res.reason || '',
                amount: adjustedTotal,
              });
              setShowRoomOverrideModal(false);
            }}
            onCancel={() => setShowRoomOverrideModal(false)}
          />
        );
      })()}

      {showOnAccountOverrideModal && onAccountMeta && (
        <ManagerApproval
          open
          posProfile={effectiveProfile}
          privilege="on_account_over_limit"
          title={t('void_return.on_account_panel_title')}
          summaryLines={[
            `${bill.name} · ${formatMoneyAmount(adjustedTotal, effectiveCurrency, effectivePrecision)}`,
            `${onAccountMeta.customer_name || onAccountMeta.customer || ''} · ${t(
              'void_return.on_account_over_limit_hint',
              { excess: formatMoneyAmount(accountExcess, accountCurrency, accountPrecision) },
            )}`,
          ]}
          reference={{ doctype: 'POS Invoice', name: bill.name }}
          claim={{
            customer: onAccountMeta.customer || hydratedCheck?.customer || '',
            company: onAccountMeta.company || '',
            proposed: proposedInAccountCurrency,
            projected: projectedBalance,
            limit: accountLimit,
            currency: accountCurrency,
          }}
          amount={accountExcess}
          percent={accountLimit > 0 ? (accountExcess * 100) / accountLimit : undefined}
          requireReason
          onApproved={(res) => {
            setOnAccountApproval({
              token: res.token || '',
              approverName: res.approverName || res.approver || '',
              reason: res.reason || '',
              amount: adjustedTotal,
            });
            setShowOnAccountOverrideModal(false);
            setError(null);
          }}
          onCancel={() => setShowOnAccountOverrideModal(false)}
        />
      )}

      {pendingApproval && (
        <ManagerApproval
          open
          posProfile={effectiveProfile}
          privilege={pendingApproval.privilege}
          title={
            pendingApproval.privilege === 'adjust_closed_check'
              ? t('void_return.mode_adjust_tender')
              : t('void_return.mode_reopen_check')
          }
          summaryLines={[
            `${bill.name} · ${formatMoneyAmount(pendingApproval.amount, effectiveCurrency, effectivePrecision)}`,
            `${t('void_return.reason_label')}: ${selectedReason?.description || selectedReasonCode}`,
          ]}
          reference={{ doctype: 'POS Invoice', name: bill.name }}
          claim={pendingApproval.claim}
          amount={pendingApproval.approvalAmount}
          requireReason={false}
          onApproved={handleApproved}
          onCancel={() => setPendingApproval(null)}
        />
      )}
    </>
  );
}
